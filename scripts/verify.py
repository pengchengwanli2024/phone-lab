#!/usr/bin/env python3
"""Repeatable offline Commerce gates, run only in a disposable source copy."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'commerce'))
from verification_scope import changed_files, required_gate_ids, source_fingerprint, source_hashes, source_paths

OUTPUT = ROOT / '.local/agent-team/builder'
FAST_MODULES = ['test_a2ui_cost', 'test_product_workspace', 'test_listing_workspace', 'test_full_flow']
FULL_MODULES = FAST_MODULES + ['test_product_evidence', 'test_sourcing_channels', 'test_sourcing_integrity',
                               'test_ui_workflow_acceptance', 'test_service', 'test_copilot_transport', 'test_copilot_capabilities',
                               'test_operating_pipeline', 'test_operating_video_policy', 'test_operating_budget',
                               'test_mobile_control', 'test_mobile_control_integration', 'test_operating_control', 'test_operating_loop', 'test_task_dispatch', 'test_operating_health', 'test_acceptance_index', 'test_operating_loop_mobile', 'test_operating_retrospect', 'test_backup_restore', 'test_manage_health', 'test_agent_text_fence', 'test_trigger_failure_spacing', 'test_trigger_failure_spacing_seam', 'test_trigger_firing', 'test_team_prompt_safety_integration', 'test_phone_screen', 'test_phone_screen_actions', 'test_decision_checks', 'test_decision_checks_mcp', 'test_ozon_read_backoff', 'test_attempt_outcome', 'test_ozon_accounts', 'test_live_connections',
                               'test_catalog_store_identity','test_media_library','test_intel_opportunities','test_local_model_supervisor','test_catalog_media_integration','test_ozon_search_terms','test_workspace_content_citations','test_market_research_contract','test_catalog_evidence_media',
                               'test_workspace_research', 'test_workspace_research_stdio', 'test_listing_lineage', 'test_state_migration',
                               'test_attention', 'test_evidence_capacity', 'test_host_execution', 'test_intel_articles', 'test_supply_quotes',
                               'test_creative_readiness', 'test_ozon_selection_preflight', 'test_trial_cost',
                               'test_artifact_contracts', 'test_settlement_reconciliation', 'test_usage_receipts', 'test_execution_routing_configuration', 'test_release_preflight', 'test_message_delivery', 'test_install_app', 'test_evidence_packs',
                               'test_manage', 'test_mcp_server', 'test_ozon_reader', 'test_react_page',
                               'test_cost_scenarios', 'test_ops_alerts', 'test_order_support', 'test_order_fulfillment', 'test_listing_reconciliation', 'test_experiment_ledger', 'test_sop_library',
                               'test_listing_actions', 'test_listing_actions_transport', 'test_listing_inheritance',
                               'test_listing_inheritance_transport', 'test_listing_release',
                               'test_listing_release_transport', 'test_listing_review_transport',
                               'test_listing_schema', 'test_listing_schema_transport',
                               'test_listing_submission_mcp', 'test_listing_submission_protocol',
                               'test_listing_submissions', 'test_listing_transport',
                               'test_delivery_review', 'test_owner_review', 'test_owner_review_mcp',
                               'test_product_media', 'test_shipping_packing', 'test_shipping_rates', 'test_shipping_transport', 'test_business_workflows',
                               'test_workflow_versions', 'test_workflow_schedule', 'test_workflow_continuity', 'test_copilot_store_scope', 'test_organization', 'test_model_routes',
                               'test_copilot_memory_scope', 'test_host_auto_routing_contract', 'test_skill_readiness',
                               'test_agent_runtime', 'test_autonomy', 'test_chain_budget', 'test_state_recovery',
                               'test_runtime_supervision', 'test_host_auto_research_contract',
                               'test_host_continuation_contract', 'test_host_diagnostics',
                               'test_host_native_receipts', 'test_host_native_transport',
                               'test_host_parent_fencing', 'test_host_pipeline',
                               'test_host_recovery_contract', 'test_host_worker_http',
                               'test_sealeap_draft_protocol', 'test_capability_mcp', 'test_phone_bridge', 'test_store_scopes',
                               'test_agent_protocols', 'test_model_providers', 'test_execution_history',
                               'test_paos_round2', 'test_crawler_endurance', 'test_team_access', 'test_object_search', 'test_goal_trace',
                               'test_device_access', 'test_mobile_app',
                               # The extension runtime executes scheduled read-only work; its failure path is
                               # shared by every schedule, so its suites are part of the full profile.
                               'test_extension_failure', 'test_extension_runtime', 'test_extension_runtime_agents', 'test_extension_runtime_cancellation',
                               'test_extension_runtime_deadlines', 'test_extension_runtime_media', 'test_extension_runtime_network',
                               'test_extension_runtime_output_contract', 'test_extension_runtime_schedules',
                               'test_channel_evidence', 'test_protocol_negotiation', 'test_skill_evaluations',
                               'test_memory_evaluations', 'test_model_evaluations', 'test_fulfillment_ledger',
                               'test_product_identity_mapping', 'test_phone_fleet', 'test_source_privacy',
                               'test_storefront_drafts', 'test_crawler_operations',
                               'test_ozon_finance_guard', 'test_mcp_disclosure']
NOT_COVERED = ['Native Harness/Codex/Hermes desktop interaction and host versions',
               'Physical devices, real stores, provider models, payments, messages and publishing',
               'Python suites outside the explicit profile allowlist; whole-product acceptance',
               'Open-source release sanitization and public Git history/attachments']


def copy_sources(root, destination):
    manifest = {}
    for rel in sorted(source_paths(root)):
        data = (root / rel).read_bytes()
        target = destination / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        manifest[str(rel)] = hashlib.sha256(data).hexdigest()
    return manifest


def validate_browser_report(report, expected):
    try:
        good = (report.get('completed') is True and report.get('sourceStable') is True
                and report.get('errors') == [] and report.get('external') == [] and report.get('checks')
                and report.get('requirements') and all(row.get('passed') is True for row in report['requirements'])
                and report['startHashes']['commerce/web/workbench.sources.json'] == expected)
    except (KeyError, TypeError):
        good = False
    if not good:
        raise ValueError('incomplete, failed or wrong-candidate browser interaction receipt')


def node_test_summary(output):
    summary = {name: int(value) for name, value in re.findall(r'^(?:#|ℹ) (tests|pass|fail|cancelled|skipped|todo) (\d+)\s*$', output, re.M)}
    if (not summary.get('tests') or summary.get('pass') != summary['tests']
            or any(summary.get(name) != 0 for name in ('fail', 'cancelled', 'skipped', 'todo'))):
        raise ValueError('missing Node test summary, empty suite or non-passing test')
    return summary


def validate_control_report(report, expected):
    required = {'scope_and_budget', 'original_task_write_and_readback', 'refresh_preserves_original_task',
                'viewport_1440_light', 'viewport_390_dark', 'synthetic_does_not_leak_into_live',
                'ozon_account_save_and_switch', 'ozon_accounts_credentials_hidden', 'multi_platform_bind_and_readback'}
    checks = report.get('checks', [])
    if (report.get('completed') is not True or report.get('sourceStable') is not True
            or report.get('errors') != [] or report.get('external') != [] or report.get('fatal')
            or report.get('sourceSha256') != expected or not isinstance(checks, list)
            or any(not isinstance(row, dict) or row.get('passed') is not True for row in checks)
            or not required.issubset({row.get('name') for row in checks})):
        raise ValueError('incomplete or wrong-candidate operating control browser receipt')


def validate_loop_report(report, expected):
    required = {'saved_grant_is_disabled_and_idle', 'daily_parallel_and_expiry_fields_persist',
                'stage_owner_proposal_waits_for_decision',
                'approval_resumes_original_handoff_once', 'unchanged_evidence_stays_idle', 'disable_keeps_history',
                'viewport_1440_light', 'viewport_390_dark', 'synthetic_does_not_leak_into_live',
                'run_health_reads_real_checks_and_backup_setting_persists',
                'consecutive_failures_halt_and_require_review', 'expired_grant_stops_new_dispatch'}
    checks = report.get('checks', [])
    if (report.get('completed') is not True or report.get('sourceStable') is not True
            or report.get('errors') != [] or report.get('external') != [] or report.get('fatal')
            or report.get('sourceSha256') != expected or not isinstance(checks, list)
            or any(not isinstance(row, dict) or row.get('passed') is not True for row in checks)
            or not required.issubset({row.get('name') for row in checks})):
        raise ValueError('incomplete or wrong-candidate operating loop browser receipt')


def validate_catalog_report(report, expected_sources):
    keys = ('commerce/web/workbench.bundle.js', 'commerce/web/product-workspace.bundle.js',
            'commerce/web/catalog-ui.js', 'commerce/web/catalog-presentation.js',
            'commerce/web/media-library-ui.js')
    if (report.get('status') != 'passed' or report.get('phase') != 'browser'
            or report.get('ui_verified') is not True or report.get('synthetic_fixture') is not True
            or report.get('errors') != [] or report.get('external') != []
            or report.get('unexpectedWrites') != [] or report.get('error')
            or not isinstance(report.get('checks'), list) or len(report['checks']) < 4
            or report.get('startHashes') != report.get('endHashes')
            or set(report.get('startHashes', {})) != set(keys)
            or any(report['startHashes'][key] != expected_sources.get(key) for key in keys)):
        raise ValueError('incomplete or wrong-candidate catalog/library browser receipt')


WIZARD_CHECKS = {
    'four wizard views are reachable from the shared top navigation',
    'candidate pool shows coverage, unknown dimension, licence block and dedup without collecting',
    '5-piece/1-piece, 8h/10h and temperature conflicts block the external publish button',
    'branch contribution reproduces the documented 85/10/5 = 69.5 RUB example',
    'branch contribution uses the submitted batch and sources and never calculates hidden sample data',
    'unproven claim blocks its field in the Russian draft view',
    'receipt view separates acceptance, import, review and sellability states',
    'mature-batch retrospect compares predicted with actual and never auto-scales',
    'supplied retrospect rejects inconsistent settlement counts and explains route and stockout limits',
    'edited and delayed calculations stay bound to their submitted input and retain drafts across views',
    '1440px light and 390px dark render without horizontal overflow',
    'the verification view is operable from the keyboard alone with reduced motion',
    'a repeated receipt keeps the draft, focus and scroll position',
}


def validate_wizard_report(report):
    """The wizard receipt must prove a real browser loop, read-only, with no store writes."""
    if type(report) is not dict:
        raise ValueError('wizard_report_invalid')
    checks = report.get('checks')
    if type(checks) is not list or set(checks) != WIZARD_CHECKS:
        raise ValueError('wizard_report_checks_incomplete')
    if report.get('errors') or report.get('external'):
        raise ValueError('wizard_report_unclean')
    if report.get('read_only') is not True or report.get('store_writes') != 0:
        raise ValueError('wizard_report_not_read_only')
    calls = report.get('calls')
    if type(calls) is not list:
        raise ValueError('wizard_report_calls_missing')
    for required in ('commerce_ozon_candidate_pool', 'commerce_ozon_selection_preflight',
                     'commerce_ozon_branch_contribution', 'commerce_listing_lineage_audit',
                     'commerce_ozon_receipt_states', 'commerce_ozon_trial_retrospect'):
        if required not in calls:
            raise ValueError('wizard_report_missing_call:' + required)


def validate_team_access_report(report):
    """Team policy UI may write local contracts, never open remote transport."""
    if type(report) is not dict:
        raise ValueError('team_access_report_invalid')
    if report.get('completed') is not True:
        raise ValueError('team_access_report_incomplete')
    if report.get('errors') or report.get('external'):
        raise ValueError('team_access_report_unclean')
    if report.get('remote_access_enabled') is not False:
        raise ValueError('team_access_remote_must_remain_disabled')
    checks = report.get('checks')
    if type(checks) is not list or len(checks) < 7:
        raise ValueError('team_access_checks_incomplete')
    calls = report.get('calls')
    if type(calls) is not list:
        raise ValueError('team_access_calls_missing')
    for required in (
        'commerce_team_member_save',
        'commerce_team_member_enable',
        'commerce_team_grant_save',
        'commerce_team_grant_enable',
        'commerce_team_access_check',
        'commerce_team_member_revoke',
    ):
        if required not in calls:
            raise ValueError('team_access_missing_call:' + required)


def validate_mobile_pwa_report(report):
    """The PWA preview proves pairing/revocation but no remote or business actions."""
    if type(report) is not dict or report.get('completed') is not True:
        raise ValueError('mobile_pwa_report_incomplete')
    if report.get('errors') or report.get('external'):
        raise ValueError('mobile_pwa_report_unclean')
    if report.get('remote_access_enabled') is not False:
        raise ValueError('mobile_pwa_remote_access_must_stay_disabled')
    if any(
        report.get(key) is not False
        for key in ('unrestricted_business_data_exposed', 'object_payload_exposed', 'actions_enabled')
    ):
        raise ValueError('mobile_pwa_boundary_weakened')
    if report.get('business_data_exposed') is not True:
        raise ValueError('mobile_pwa_scoped_task_projection_missing')
    if type(report.get('checks')) is not list or len(report['checks']) < 5:
        raise ValueError('mobile_pwa_checks_incomplete')


def validate_model_evaluation_report(report, expected):
    """Browser review binds exact run evidence and keeps external execution closed."""
    required = {
        'evaluation_list_and_pending_case_rendered',
        'evaluation_created_from_selected_terminal_run',
        'matching_terminal_run_listed_without_content_export',
        'explicit_run_evidence_read',
        'explicit_domain_and_human_review_recorded',
        'review_survives_reload',
        'viewport_1440_light',
        'viewport_390_dark',
        'narrow_controls_meet_44px',
    }
    checks = report.get('checks') if isinstance(report, dict) else None
    if (
        not isinstance(report, dict)
        or report.get('completed') is not True
        or report.get('sourceStable') is not True
        or report.get('errors') != []
        or report.get('external') != []
        or report.get('sourceSha256') != expected
        or report.get('externalExecutionAllowed') is not False
        or not isinstance(checks, list)
        or any(not isinstance(row, dict) or row.get('passed') is not True for row in checks)
        or not required.issubset({row.get('name') for row in checks})
    ):
        raise ValueError('incomplete or unsafe model evaluation interaction receipt')


def validate_fulfillment_report(report, expected):
    """Local shipment evidence may be written, but no carrier or store action."""
    required = {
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
    }
    checks = report.get('checks') if isinstance(report, dict) else None
    if (
        not isinstance(report, dict)
        or report.get('completed') is not True
        or report.get('sourceStable') is not True
        or report.get('errors') != []
        or report.get('external') != []
        or report.get('sourceSha256') != expected
        or report.get('externalExecutionAllowed') is not False
        or not isinstance(checks, list)
        or any(not isinstance(row, dict) or row.get('passed') is not True for row in checks)
        or not required.issubset({row.get('name') for row in checks})
    ):
        raise ValueError('incomplete or unsafe fulfillment interaction receipt')


def validate_product_identity_report(report, expected):
    """Candidate identity stays local while exact SKU mapping and invalidation are proven."""
    required = {
        'candidate_unmapped_gap_rendered',
        'exact_inventory_target_saved_and_read_back',
        'mapping_changes_workspace_source_and_invalidates_plan',
        'mapping_revision_saved_as_new_source_version',
        'pipeline_and_store_show_same_exact_identity',
        'withdraw_preserves_target_history_and_changes_source',
        'withdrawn_mapping_survives_reload',
        'viewport_1440_light',
        'viewport_390_dark',
        'narrow_controls_meet_44px',
        'no_marketplace_or_inventory_write',
    }
    checks = report.get('checks') if isinstance(report, dict) else None
    if (
        not isinstance(report, dict)
        or report.get('schema') != 'product-identity-browser-v1'
        or report.get('completed') is not True
        or report.get('sourceStable') is not True
        or report.get('errors') != []
        or report.get('external') != []
        or report.get('sourceSha256') != expected
        or report.get('externalExecutionAllowed') is not False
        or not isinstance(checks, list)
        or any(not isinstance(row, dict) or row.get('passed') is not True for row in checks)
        or not required.issubset({row.get('name') for row in checks})
    ):
        raise ValueError('incomplete or unsafe product identity interaction receipt')


def validate_settlement_report(report, expected):
    """Local settlement intake proves confirmation, complete and HOLD results, and reload."""
    required = {
        'settlement_preview_scoped_and_valid',
        'explicit_confirmation_saved_exact_batch',
        'complete_evidence_reconciled',
        'order_statement_export_read_only',
        'missing_evidence_kept_hold',
        'platform_accrual_is_not_payout_or_actual_contribution',
        'cash_differences_do_not_cancel_across_periods',
        'saved_reconciliation_survives_late_refund',
        'batch_scope_and_result_survive_reload',
        'viewport_1440_light',
        'viewport_390_dark',
        'narrow_controls_meet_44px',
        'no_platform_currency_or_external_write',
    }
    checks = report.get('checks') if isinstance(report, dict) else None
    if (
        not isinstance(report, dict)
        or report.get('schema') != 'settlement-reconciliation-browser-v1'
        or report.get('completed') is not True
        or report.get('sourceStable') is not True
        or report.get('errors') != []
        or report.get('external') != []
        or report.get('sourceSha256') != expected
        or report.get('externalExecutionAllowed') is not False
        or report.get('currencyConversion') is not False
        or report.get('platformWrites') is not False
        or not isinstance(checks, list)
        or any(not isinstance(row, dict) or row.get('passed') is not True for row in checks)
        or not required.issubset({row.get('name') for row in checks})
    ):
        raise ValueError('incomplete or unsafe settlement interaction receipt')


def validate_message_delivery_report(report, expected):
    """Local manifests and operator receipts must never claim channel delivery."""
    required = {
        'reviewed_draft_and_channel_rendered',
        'manifest_prepared_without_transport',
        'operator_receipts_saved_and_unverified',
        'history_reopens_exact_manifest',
        'viewport_1440_light',
        'viewport_390_dark',
        'narrow_controls_meet_44px',
        'no_channel_send_or_automatic_retry',
    }
    checks = report.get('checks') if isinstance(report, dict) else None
    if (
        not isinstance(report, dict)
        or report.get('schema') != 'message-delivery-browser-v1'
        or report.get('completed') is not True
        or report.get('sourceStable') is not True
        or report.get('errors') != []
        or report.get('external') != []
        or report.get('sourceSha256') != expected
        or report.get('externalExecutionAllowed') is not False
        or report.get('deliveryVerified') is not False
        or not isinstance(checks, list)
        or any(not isinstance(row, dict) or row.get('passed') is not True for row in checks)
        or not required.issubset({row.get('name') for row in checks})
    ):
        raise ValueError('incomplete or unsafe message delivery interaction receipt')


def validate_product_decision_report(report, expected):
    """A frozen review exports a decision sheet without raw sources or execution rights."""
    required = {
        'frozen_hold_review_rendered',
        'decision_sheet_downloaded',
        'decision_sheet_survives_reload',
        'old_decision_keeps_basis_after_quote_reselection',
        'new_review_downloads_current_quote_and_cost',
        'historical_decision_mcp_stdio_matches_browser',
        'missing_demand_opens_original_evidence_editor',
        'demand_metric_requires_retraceable_source',
        'competitor_offer_units_saved_and_price_groups_isolated',
        'historical_review_opens_exact_source_and_returns_focus',
        'trial_packaging_is_measured_and_preserved_with_archived_document',
        'planned_price_is_checked_against_documented_costs',
        'viewport_1440_light',
        'viewport_390_dark',
        'narrow_controls_meet_44px',
        'no_purchase_listing_or_external_execution',
    }
    checks = report.get('checks') if isinstance(report, dict) else None
    if (
        not isinstance(report, dict)
        or report.get('schema') != 'product-decision-browser-v1'
        or report.get('completed') is not True
        or report.get('sourceStable') is not True
        or report.get('errors') != []
        or report.get('external') != []
        or report.get('sourceSha256') != expected
        or report.get('externalExecutionAllowed') is not False
        or not isinstance(checks, list)
        or any(not isinstance(row, dict) or row.get('passed') is not True for row in checks)
        or not required.issubset({row.get('name') for row in checks})
    ):
        raise ValueError('incomplete or unsafe product decision interaction receipt')


def validate_live_setup_report(report, expected):
    """Ozon setup and scope review stay synthetic, read-only and privacy-bounded."""
    required = {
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
    checks = report.get('checks') if isinstance(report, dict) else None
    if (
        not isinstance(report, dict)
        or report.get('schema') != 'live-setup-browser-v1'
        or report.get('status') != 'passed'
        or report.get('completed') is not True
        or report.get('synthetic') is not True
        or report.get('sourceStable') is not True
        or report.get('sourceSha256') != expected
        or report.get('readOnly') is not True
        or report.get('externalExecutionAllowed') is not False
        or report.get('externalMessagesSent') is not False
        or report.get('platformWrites') is not False
        or report.get('errors') != []
        or report.get('external') != []
        or not isinstance(checks, list)
        or any(not isinstance(row, dict) or row.get('passed') is not True for row in checks)
        or not required.issubset({row.get('name') for row in checks})
    ):
        raise ValueError('incomplete or unsafe live setup interaction receipt')


def validate_business_completion_report(report, expected):
    """Quotation, content delivery and readiness flows remain local and version-bound."""
    required = {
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
    checks = report.get('checks') if isinstance(report, dict) else None
    if (
        not isinstance(report, dict)
        or report.get('schema') != 'business-completion-browser-v1'
        or report.get('status') != 'passed'
        or report.get('completed') is not True
        or report.get('sourceStable') is not True
        or report.get('sourceSha256') != expected
        or report.get('readOnly') is not True
        or report.get('externalExecutionAllowed') is not False
        or report.get('platformWrites') is not False
        or report.get('messagesSent') is not False
        or report.get('errors') != []
        or report.get('external') != []
        or not isinstance(checks, list)
        or any(not isinstance(row, dict) or row.get('passed') is not True for row in checks)
        or not required.issubset({row.get('name') for row in checks})
    ):
        raise ValueError('incomplete or unsafe business completion interaction receipt')


def validate_submission_report(report, expected, mode):
    """Updates, unknown outcomes and first launches stay synthetic and single-shot."""
    names = {
        'unknown_result_never_replays_and_requires_fresh_proof' if mode == 'unknown' else 'known_task_receipt_submits_once',
        'truthful_export_and_responsive_review',
        'older_service_hides_submission_controls',
    }
    if mode == 'unknown':
        names.add('owner_resolution_archives_original_capture')
    if mode == 'first-trial':
        names.add('first_trial_preserves_candidate_approvals_and_readback')
    details = report.get('checkDetails') if isinstance(report, dict) else None
    state = report.get('qaSubmission') if isinstance(report, dict) else None
    if (
        not isinstance(report, dict)
        or report.get('schema') != 'listing-submission-browser-v1'
        or report.get('mode') != mode
        or report.get('status') != 'Passed'
        or report.get('synthetic') is not True
        or report.get('candidate_manifest_sha256') != expected
        or report.get('platformSubmissionVerified') is not False
        or report.get('realExternalNetworkUsed') is not False
        or report.get('page_errors') != []
        or report.get('external_requests') != []
        or report.get('before') != report.get('after')
        or not isinstance(state, dict)
        or state.get('writes') != 1
        or (mode == 'first-trial' and state.get('first_trial') is not True)
        or not isinstance(details, list)
        or any(not isinstance(row, dict) or row.get('passed') is not True for row in details)
        or not names.issubset({row.get('name') for row in details})
    ):
        raise ValueError('incomplete or unsafe listing submission interaction receipt')


def validate_acceptance_index_report(report, expected):
    """Every requirement remains visibly split between local evidence and external signoff."""
    required = {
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
    checks = report.get('checks') if isinstance(report, dict) else None
    if (
        not isinstance(report, dict)
        or report.get('schema') != 'acceptance-index-browser-v1'
        or report.get('status') != 'Passed'
        or report.get('completed') is not True
        or report.get('synthetic') is not True
        or report.get('indexReadOnly') is not True
        or report.get('localEvidenceWriteOnly') is not True
        or report.get('externalExecutionAllowed') is not False
        or report.get('requirementsTotal') != 42
        or report.get('localEvidenceLinked') != 42
        or report.get('externalSignoffRecorded') != 0
        or report.get('syntheticExternalSignoffRecorded') != 1
        or report.get('syntheticExternalSignoffAfterBatch') != 2
        or report.get('syntheticBatchImportCount') != 1
        or not isinstance(report.get('syntheticExternalRecordId'), str)
        or not report.get('syntheticExternalRecordId')
        or report.get('receiptSynthetic') is not True
        or report.get('sourceSha256') != expected
        or report.get('groupCounts') != {
            'business': 12,
            'automation': 8,
            'interface': 8,
            'capabilities': 8,
            'operations': 6,
        }
        or not isinstance(checks, list)
        or any(not isinstance(row, dict) or row.get('passed') is not True for row in checks)
        or not required.issubset({row.get('name') for row in checks})
        or report.get('page_errors') != []
        or report.get('external_requests') != []
    ):
        raise ValueError('incomplete or unsafe acceptance index interaction receipt')


def validate_research_report(report, expected_sources):
    keys = {'commerce/web/workbench.sources.json', 'commerce/web/workbench.bundle.js',
            'commerce/web/workbench.html', 'commerce/web/product-workspace.bundle.js',
            'commerce/web/product-research-editor.js'}
    required = {'same_page_edit_save_readback', 'refresh_preserves_saved_revision',
                'changed_source_head_rejects_and_preserves_input', 'sparse_hold_record_opens',
                'issue_link_focus_visible', 'inflight_mode_switch_keeps_original_editor',
                'unknown_mode_switch_and_same_request_recovery', 'ordinary_dirty_can_be_discarded'}
    if not isinstance(report, dict):
        raise ValueError('invalid research form browser receipt')
    checks, start, end = report.get('checks'), report.get('startHashes'), report.get('endHashes')
    good = (report.get('schema') == 'product-research-browser-v1' and report.get('status') == 'passed'
            and report.get('completed') is True and report.get('syntheticFixture') is True
            and report.get('sourceStable') is True and not report.get('fatal')
            and report.get('errors') == [] and report.get('external') == []
            and isinstance(checks, list) and bool(checks)
            and all(isinstance(row, dict) and isinstance(row.get('name'), str)
                    and bool(row['name']) and row.get('passed') is True for row in checks)
            and required.issubset({row['name'] for row in checks})
            and isinstance(start, dict) and isinstance(end, dict)
            and set(start) == keys and set(end) == keys and start == end
            and all(isinstance(start[key], str) and re.fullmatch(r'[a-f0-9]{64}', start[key])
                    and start[key] == expected_sources.get(key) for key in keys))
    if not good:
        raise ValueError('incomplete, failed or wrong-candidate research form browser receipt')


def stop_group(process):
    # Only this gate's new process group; no pkill, shared services or ports.
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def run_command(name, command, cwd, env, log_path, timeout):
    started = time.monotonic()
    result = {'id': name, 'command': [str(x) for x in command], 'cwd': str(cwd),
              'log': str(log_path), 'timeout_seconds': timeout}
    process = None
    with log_path.open('w', encoding='utf-8') as log:
        try:
            process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                       stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            result['exit_code'] = process.wait(timeout=timeout)
            result['status'] = 'passed' if result['exit_code'] == 0 else 'failed'
        except subprocess.TimeoutExpired:
            result.update(status='timed_out', exit_code=124)
            log.write('\nVerifier timeout; terminating only the owned process group.\n')
        except OSError as error:
            result.update(status='blocked', exit_code=127)
            log.write(type(error).__name__ + ': executable or working directory unavailable\n')
        finally:
            if process is not None:
                stop_group(process)
                process.wait()
    result['duration_seconds'] = round(time.monotonic() - started, 3)
    return result


def python_path(explicit):
    if explicit:
        candidate = Path(explicit).expanduser().absolute()
        return str(candidate)
    for candidate in (ROOT / '.local/crawlers/venv/bin/python', ROOT / '.local/commerce-runtime/venv/bin/python',
                      ROOT / '.venv/bin/python', ROOT / 'venv/bin/python'):
        if candidate.is_file():
            return str(candidate)  # Resolving the symlink would lose venv identity.
    return sys.executable


def playwright_path(explicit):
    if explicit:
        p = Path(explicit).expanduser()
        return p.absolute().as_uri() if p.exists() else explicit
    candidates = [ROOT / 'commerce/workbench/node_modules/playwright/index.mjs']
    candidates += sorted((Path.home() / '.npm/_npx').glob('*/node_modules/playwright/index.mjs'))
    # An interrupted npx download can leave playwright without its core package.
    return next((p.as_uri() for p in candidates
                 if p.is_file() and (p.parent.parent / 'playwright-core' / 'package.json').is_file()), '')


def chrome_path(explicit):
    if explicit:
        return str(Path(explicit).expanduser().absolute())
    candidates = [Path('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')]
    candidates += [Path(p) for name in ('chromium', 'chromium-browser', 'google-chrome') if (p := shutil.which(name))]
    return next((str(p) for p in candidates if p.is_file()), '')


def isolated_environment(work, snapshot, python, node, playwright, chrome, temp=None):
    home = work / 'home'; home.mkdir(exist_ok=True)
    if temp is None:
        temp = work / 'tmp'; temp.mkdir(exist_ok=True)
    bin_dir = work / 'bin'; bin_dir.mkdir()
    for name in ('python', 'python3'):
        wrapper = bin_dir / name
        wrapper.write_text('#!/bin/sh\nexec ' + shlex.quote(python) + ' "$@"\n')
        wrapper.chmod(0o700)
    # No inherited tokens, provider URLs, proxies, QA flags, state or NODE_OPTIONS.
    env = {'PATH': os.pathsep.join([str(bin_dir), str(Path(node).parent), '/opt/homebrew/bin', '/usr/local/bin', '/usr/bin', '/bin']),
           'HOME': str(home), 'TMPDIR': str(temp) + os.sep, 'LANG': 'en_US.UTF-8', 'TZ': 'UTC',
           'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONNOUSERSITE': '1',
           'PYTHONPATH': os.pathsep.join(str(snapshot / p) for p in ('scripts/verification', 'commerce', 'commerce/qa')),
           'COMMERCE_STATE': str(work / 'state'), 'COMMERCE_PYTHON': python,
           'VERIFY_PORTS_FILE': str(work / 'ports.jsonl'), 'VERIFY_DENIALS_FILE': str(work / 'network-denials.jsonl'),
           'NODE_OPTIONS': '--require=' + str(snapshot / 'scripts/verification/network_guard.cjs'),
           'npm_config_cache': str(work / 'npm-cache'), 'npm_config_audit': 'false', 'npm_config_fund': 'false',
           'npm_config_update_notifier': 'false', 'PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD': '1',
           'PLAYWRIGHT_MODULE': playwright, 'CHROME_PATH': chrome}
    return env


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
    temporary.replace(path)


def static_check(root):
    count = 0
    for rel in source_paths(root):
        if rel.suffix == '.py':
            compile((root / rel).read_bytes(), str(rel), 'exec')
            count += 1
    node = shutil.which('node')
    if not node:
        raise RuntimeError('node executable required')
    js = [str(p) for p in source_paths(root) if p.suffix in {'.js', '.mjs', '.cjs'}]
    for rel in js:
        subprocess.run([node, '--check', rel], cwd=root, check=True)
    print(json.dumps({'python_compiled': count, 'javascript_parsed': len(js), 'scope': 'Commerce, crawler imports and verifier sources'}))


def report_markdown(receipt):
    lines = ['# Builder verification', '', 'Task state: awaiting_review. Verification: ' + receipt['verification_status'] + '.',
             '', 'Profile: ' + receipt['profile'] + '; exit code: ' + str(receipt['exit_code']) +
             '; duration: ' + str(receipt['duration_seconds']) + 's.', '',
             'Receipt: `' + receipt['receipt_path'] + '`. Logs and failure evidence remain in this run directory.', '',
             '| Gate | Status | Exit | Seconds |', '| --- | --- | --- | --- |']
    for step in receipt['commands']:
        lines.append('| {id} | {status} | {exit_code} | {duration_seconds} |'.format(**step))
    for step in receipt['commands']:
        if step['status'] != 'passed':
            lines += ['', '- ' + step['id'] + ': ' + step.get('reason', 'See retained log `' + step.get('log', '') + '`.')]
    if receipt.get('source_drift'):
        lines += ['', 'Source drift (invalidates the run): ' + ', '.join('`'+p+'`' for p in receipt['source_drift'])]
    if receipt.get('error'):
        lines += ['', 'Orchestrator: ' + receipt['error']]
    if receipt.get('python_tests'):
        p = receipt['python_tests']
        lines += ['', 'Python: ' + str(p['tests_run']) + ' executed, ' + str(len(p['failures'])) + ' failures, ' + str(len(p['errors'])) + ' errors, ' + str(p['skipped_count']) + ' skipped.']
    if receipt.get('browser_summary'):
        lines += ['', 'Browser: ' + json.dumps(receipt['browser_summary'], ensure_ascii=False)]
    lines += ['', 'Coverage: Python modules `' + ', '.join(receipt['python_modules']) +
              '`, existing npm unit suite/typecheck, generated sync, static syntax, and required synthetic HTTP/browser interaction.',
              '', 'Source files changed during run: ' + str(len(receipt.get('source_drift', []))) + '.', '', 'Not covered:', '']
    lines += ['- ' + value for value in NOT_COVERED]
    lines += ['', 'No real store state/configuration is copied. Only this run’s scratch tree and owned child process groups are cleaned.',
              'A failed gate, missing dependency, skipped Python test, missing interaction receipt or source drift prevents success.',
              'No main-controller acceptance is implied by this execution report.', '']
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', choices=('full', 'fast'), default='full')
    parser.add_argument('--python', default=os.environ.get('COMMERCE_PYTHON'))
    parser.add_argument('--static', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.static:
        static_check(ROOT)
        return 0
    OUTPUT.mkdir(parents=True, exist_ok=True, mode=0o700)
    run_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ-') + uuid.uuid4().hex[:10]
    run_dir = OUTPUT / 'runs' / run_id; run_dir.mkdir(parents=True, mode=0o700)
    started = time.monotonic()
    receipt = {'schema_version': 1, 'run_id': run_id, 'status': 'working', 'profile': args.profile,
               'started_at': datetime.now(timezone.utc).isoformat(), 'commands': [],
               'python_modules': FAST_MODULES if args.profile == 'fast' else FULL_MODULES,
               'required_gates': required_gate_ids(args.profile), 'not_covered': NOT_COVERED,
               'receipt_path': str((run_dir / 'receipt.json').relative_to(ROOT)),
               'isolation': {'source_copy': True, 'inherited_credentials': False, 'network': 'registered fixture loopback only; browser blocks external routes',
                             'shared_service_restart': False, 'real_store_state': False},
               'verification_status': 'running', 'exit_code': 1}
    write_json(run_dir / 'receipt.json', receipt)
    write_json(OUTPUT / 'latest.json', receipt)
    work = Path(tempfile.mkdtemp(prefix='scratch-', dir=run_dir))
    # Keep TMPDIR short so Chromium SingletonSocket stays under Linux's 108-byte sun_path limit.
    temp_root = Path(tempfile.mkdtemp(prefix='plv-'))
    snapshot = work / 'source'
    try:
        receipt['source_hashes'] = copy_sources(ROOT, snapshot)
        receipt['source_fingerprint_sha256'] = source_fingerprint(receipt['source_hashes'])
        python = python_path(args.python)
        node = shutil.which('node') or 'node'
        npm = shutil.which('npm') or 'npm'
        playwright = playwright_path(os.environ.get('PLAYWRIGHT_MODULE'))
        chrome = chrome_path(os.environ.get('CHROME_PATH'))
        env = isolated_environment(work, snapshot, python, node, playwright, chrome, temp=temp_root)
        for folder in ('commerce/workbench', 'commerce/workbench/map'):
            dependency = ROOT / folder / 'node_modules'
            if dependency.is_dir():
                (snapshot / folder / 'node_modules').symlink_to(dependency, target_is_directory=True)
        evidence = run_dir / 'evidence'; evidence.mkdir()
        env['QA_OUTPUT_DIR'] = str(evidence)
        dependencies = snapshot / 'scripts/verification/dependencies.py'
        node_dependencies = snapshot / 'scripts/verification/dependencies.mjs'
        commands = [
            ('python-dependencies', [python, str(dependencies)], '.', 30, []),
            ('node-dependencies', [node, str(node_dependencies), 'packages'], '.', 30, []),
            ('browser-dependencies', [node, str(node_dependencies), 'browser'], '.', 30, ['node-dependencies']),
            ('verifier-tests', [python, '-m', 'unittest', 'discover', '-s', 'scripts/tests', '-p', 'test_*.py', '-v'], '.', 60, ['python-dependencies']),
            ('overview-docs', [python, 'scripts/check_project_overview.py'], '.', 30, ['python-dependencies']),
            ('static', [python, 'scripts/verify.py', '--static'], '.', 120, ['python-dependencies', 'node-dependencies']),
            ('generated-sync', [python, 'commerce/ui/build.py', '--check'], '.', 180, ['python-dependencies', 'node-dependencies']),
            ('types', [npm, 'run', 'check'], 'commerce/workbench', 120, ['node-dependencies']),
            ('frontend-unit', [npm, 'test'], 'commerce/workbench', 180, ['python-dependencies', 'node-dependencies']),
            ('python-unit', [python, 'scripts/verification/unittest_gate.py', '--output', str(evidence / 'python-unit.json'), *receipt['python_modules']], '.', 900, ['python-dependencies']),
            ('browser-interaction', [node, 'commerce/qa/modern_web_regression.mjs'], '.', 360, ['python-dependencies', 'node-dependencies', 'browser-dependencies']),
        ]
        if args.profile == 'full':
            commands.append(('operating-control-browser', [node, 'commerce/qa/operating_control_ui.mjs'], '.', 180,
                             ['python-dependencies', 'node-dependencies', 'browser-dependencies']))
            commands.append(('acceptance-index-browser', [node, 'commerce/qa/acceptance_index_ui.mjs'], '.', 180,
                             ['python-dependencies', 'node-dependencies', 'browser-dependencies']))
            commands.append(('operating-loop-browser', [node, 'commerce/qa/operating_loop_ui.mjs'], '.', 180,
                             ['python-dependencies', 'node-dependencies', 'browser-dependencies']))
            commands.append(('catalog-library-browser', [node, 'commerce/qa/catalog_library_ui.mjs'], '.', 180,
                             ['python-dependencies', 'node-dependencies', 'browser-dependencies']))
            commands.append(('product-research-browser', [node, 'commerce/qa/product_research_ui.mjs'], '.', 240,
                             ['python-dependencies', 'node-dependencies', 'browser-dependencies']))
            commands.append(('ozon-wizard-browser', [node, 'commerce/qa/ozon_wizard_ui.mjs'], '.', 300,
                             ['python-dependencies', 'node-dependencies', 'browser-dependencies']))
            commands.append(('team-access-browser', [node, 'commerce/qa/team_access_ui.mjs'], '.', 180,
                             ['python-dependencies', 'node-dependencies', 'browser-dependencies']))
            commands.append(('mobile-pwa-browser', [node, 'commerce/qa/mobile_pwa_ui.mjs'], '.', 240,
                             ['python-dependencies', 'node-dependencies', 'browser-dependencies']))
            commands.append(('model-evaluation-browser', [node, 'commerce/qa/model_evaluation_ui.mjs'], '.', 180,
                             ['python-dependencies', 'node-dependencies', 'browser-dependencies']))
            commands.append(('fulfillment-browser', [node, 'commerce/qa/fulfillment_ledger_ui.mjs'], '.', 180,
                             ['python-dependencies', 'node-dependencies', 'browser-dependencies']))
            commands.append(('product-identity-browser', [node, 'commerce/qa/product_identity_ui.mjs'], '.', 240,
                             ['python-dependencies', 'node-dependencies', 'browser-dependencies']))
            commands.append(('settlement-browser', [node, 'commerce/qa/settlement_reconciliation_ui.mjs'], '.', 240,
                             ['python-dependencies', 'node-dependencies', 'browser-dependencies']))
            commands.append(('message-delivery-browser', [node, 'commerce/qa/message_delivery_ui.mjs'], '.', 240,
                             ['python-dependencies', 'node-dependencies', 'browser-dependencies']))
            commands.append(('product-decision-browser', [node, 'commerce/qa/product_decision_ui.mjs'], '.', 240,
                             ['python-dependencies', 'node-dependencies', 'browser-dependencies']))
            commands.append(('live-setup-browser', [node, 'commerce/qa/live_setup_ui.mjs'], '.', 240,
                             ['python-dependencies', 'node-dependencies', 'browser-dependencies']))
            commands.append(('business-completion-browser', [node, 'commerce/qa/business_completion_ui.mjs'], '.', 300,
                             ['python-dependencies', 'node-dependencies', 'browser-dependencies']))
            env_bin = shutil.which('env') or '/usr/bin/env'
            commands.append(('listing-submission-browser',
                             [env_bin, 'QA_SUBMISSION_ONLY=1', 'COMMERCE_QA_SUBMISSION=1', node,
                              'commerce/qa/react_workspace_regression.mjs'], '.', 240,
                             ['python-dependencies', 'node-dependencies', 'browser-dependencies']))
            commands.append(('listing-submission-unknown-browser',
                             [env_bin, 'QA_SUBMISSION_ONLY=1', 'COMMERCE_QA_SUBMISSION=1',
                              'COMMERCE_QA_SUBMISSION_UNKNOWN=1', node,
                              'commerce/qa/react_workspace_regression.mjs'], '.', 240,
                             ['python-dependencies', 'node-dependencies', 'browser-dependencies']))
            commands.append(('listing-submission-first-trial-browser',
                             [env_bin, 'QA_SUBMISSION_ONLY=1', 'COMMERCE_QA_SUBMISSION=1',
                              'COMMERCE_QA_FIRST_TRIAL_LAUNCH=1', node,
                              'commerce/qa/react_workspace_regression.mjs'], '.', 240,
                             ['python-dependencies', 'node-dependencies', 'browser-dependencies']))
        submission_modes={'listing-submission-browser':'known','listing-submission-unknown-browser':'unknown',
                          'listing-submission-first-trial-browser':'first-trial'}
        results = {}
        for name, command, cwd, timeout, prerequisites in commands:
            failed_deps = [p for p in prerequisites if results[p]['status'] != 'passed']
            if failed_deps:
                result = {'id': name, 'command': command, 'cwd': str(snapshot / cwd), 'status': 'blocked',
                          'exit_code': None, 'duration_seconds': 0, 'reason': 'Required dependency gate failed: ' + ', '.join(failed_deps)}
            else:
                gate_env = dict(env)
                print('Running ' + name + ' ...', flush=True)
                result = run_command(name, command, snapshot / cwd, gate_env, run_dir / (name + '.log'), timeout)
                if name == 'frontend-unit' and result['status'] == 'passed':
                    try:
                        receipt['frontend_tests'] = node_test_summary((run_dir / 'frontend-unit.log').read_text())
                    except ValueError as error:
                        result.update(status='failed', reason=str(error))
                if name == 'browser-interaction' and result['status'] == 'passed':
                    try:
                        browser_report = json.loads((evidence / 'browser-results.json').read_text())
                        expected = receipt['source_hashes']['commerce/web/workbench.sources.json']
                        validate_browser_report(browser_report, expected)
                        receipt['browser_checks'] = browser_report['checks']
                    except (OSError, KeyError, ValueError):
                        result.update(status='failed', reason='Missing or invalid required interaction receipt')
                if name == 'operating-control-browser' and result['status'] == 'passed':
                    try:
                        control_report = json.loads((evidence / 'operating-control-browser.json').read_text())
                        validate_control_report(control_report, receipt['source_hashes']['commerce/web/workbench.sources.json'])
                        receipt['operating_control_checks'] = control_report['checks']
                    except (OSError, KeyError, ValueError):
                        result.update(status='failed', reason='Missing or invalid operating control interaction receipt')
                if name == 'acceptance-index-browser' and result['status'] == 'passed':
                    try:
                        acceptance_report = json.loads((evidence / 'acceptance-index-browser.json').read_text())
                        validate_acceptance_index_report(
                            acceptance_report,
                            receipt['source_hashes']['commerce/web/workbench.sources.json'],
                        )
                        receipt['acceptance_index_checks'] = acceptance_report['checks']
                    except (OSError, KeyError, ValueError):
                        result.update(status='failed', reason='Missing or invalid acceptance index interaction receipt')
                if name == 'operating-loop-browser' and result['status'] == 'passed':
                    try:
                        loop_report = json.loads((evidence / 'operating-loop-browser.json').read_text())
                        validate_loop_report(loop_report, receipt['source_hashes']['commerce/web/workbench.sources.json'])
                        receipt['operating_loop_checks'] = loop_report['checks']
                    except (OSError, KeyError, ValueError):
                        result.update(status='failed', reason='Missing or invalid operating loop interaction receipt')
                if name == 'catalog-library-browser' and result['status'] == 'passed':
                    try:
                        catalog_report = json.loads((evidence / 'verification.json').read_text())
                        validate_catalog_report(catalog_report, receipt['source_hashes'])
                        receipt['catalog_library_checks'] = catalog_report['checks']
                    except (OSError, KeyError, ValueError):
                        result.update(status='failed', reason='Missing or invalid catalog/library interaction receipt')
                if name == 'ozon-wizard-browser' and result['status'] == 'passed':
                    try:
                        wizard_report = json.loads((evidence / 'ozon-wizard-browser.json').read_text())
                        validate_wizard_report(wizard_report)
                        receipt['ozon_wizard_checks'] = wizard_report['checks']
                    except (OSError, KeyError, ValueError):
                        result.update(status='failed', reason='Missing or invalid Ozon wizard interaction receipt')
                if name == 'product-research-browser' and result['status'] == 'passed':
                    try:
                        research_report = json.loads((evidence / 'product-research-browser.json').read_text())
                        validate_research_report(research_report, receipt['source_hashes'])
                        receipt['research_browser_checks'] = research_report['checks']
                    except (OSError, KeyError, ValueError):
                        result.update(status='failed', reason='Missing or invalid research form interaction receipt')
                if name == 'team-access-browser' and result['status'] == 'passed':
                    try:
                        team_report = json.loads((evidence / 'team-access-browser.json').read_text())
                        validate_team_access_report(team_report)
                        receipt['team_access_checks'] = team_report['checks']
                    except (OSError, KeyError, ValueError):
                        result.update(status='failed', reason='Missing or invalid team access interaction receipt')
                if name == 'mobile-pwa-browser' and result['status'] == 'passed':
                    try:
                        mobile_report = json.loads((evidence / 'mobile-pwa-browser.json').read_text())
                        validate_mobile_pwa_report(mobile_report)
                        receipt['mobile_pwa_checks'] = mobile_report['checks']
                    except (OSError, KeyError, ValueError):
                        result.update(status='failed', reason='Missing or invalid mobile PWA interaction receipt')
                if name == 'model-evaluation-browser' and result['status'] == 'passed':
                    try:
                        model_report = json.loads((evidence / 'model-evaluation-browser.json').read_text())
                        validate_model_evaluation_report(
                            model_report,
                            receipt['source_hashes']['commerce/web/workbench.sources.json'],
                        )
                        receipt['model_evaluation_checks'] = model_report['checks']
                    except (OSError, KeyError, ValueError):
                        result.update(status='failed', reason='Missing or invalid model evaluation interaction receipt')
                if name == 'fulfillment-browser' and result['status'] == 'passed':
                    try:
                        fulfillment_report = json.loads((evidence / 'fulfillment-browser.json').read_text())
                        validate_fulfillment_report(
                            fulfillment_report,
                            receipt['source_hashes']['commerce/web/workbench.sources.json'],
                        )
                        receipt['fulfillment_checks'] = fulfillment_report['checks']
                    except (OSError, KeyError, ValueError):
                        result.update(status='failed', reason='Missing or invalid fulfillment interaction receipt')
                if name == 'product-identity-browser' and result['status'] == 'passed':
                    try:
                        identity_report = json.loads((evidence / 'product-identity-browser.json').read_text())
                        validate_product_identity_report(
                            identity_report,
                            receipt['source_hashes']['commerce/web/workbench.sources.json'],
                        )
                        receipt['product_identity_checks'] = identity_report['checks']
                    except (OSError, KeyError, ValueError):
                        result.update(status='failed', reason='Missing or invalid product identity interaction receipt')
                if name == 'settlement-browser' and result['status'] == 'passed':
                    try:
                        settlement_report = json.loads((evidence / 'settlement-reconciliation-browser.json').read_text())
                        validate_settlement_report(
                            settlement_report,
                            receipt['source_hashes']['commerce/web/workbench.sources.json'],
                        )
                        receipt['settlement_checks'] = settlement_report['checks']
                    except (OSError, KeyError, ValueError):
                        result.update(status='failed', reason='Missing or invalid settlement interaction receipt')
                if name == 'message-delivery-browser' and result['status'] == 'passed':
                    try:
                        delivery_report = json.loads((evidence / 'message-delivery-browser.json').read_text())
                        validate_message_delivery_report(
                            delivery_report,
                            receipt['source_hashes']['commerce/web/workbench.sources.json'],
                        )
                        receipt['message_delivery_checks'] = delivery_report['checks']
                    except (OSError, KeyError, ValueError):
                        result.update(status='failed', reason='Missing or invalid message delivery interaction receipt')
                if name == 'product-decision-browser' and result['status'] == 'passed':
                    try:
                        decision_report = json.loads((evidence / 'product-decision-browser.json').read_text())
                        validate_product_decision_report(
                            decision_report,
                            receipt['source_hashes']['commerce/web/workbench.sources.json'],
                        )
                        receipt['product_decision_checks'] = decision_report['checks']
                    except (OSError, KeyError, ValueError):
                        result.update(status='failed', reason='Missing or invalid product decision interaction receipt')
                if name == 'live-setup-browser' and result['status'] == 'passed':
                    try:
                        live_report = json.loads((evidence / 'live-setup-browser.json').read_text())
                        validate_live_setup_report(
                            live_report,
                            receipt['source_hashes']['commerce/web/workbench.sources.json'],
                        )
                        receipt['live_setup_checks'] = live_report['checks']
                    except (OSError, KeyError, ValueError):
                        result.update(status='failed', reason='Missing or invalid live setup interaction receipt')
                if name == 'business-completion-browser' and result['status'] == 'passed':
                    try:
                        completion_report = json.loads((evidence / 'business-completion-browser.json').read_text())
                        validate_business_completion_report(
                            completion_report,
                            receipt['source_hashes']['commerce/web/workbench.sources.json'],
                        )
                        receipt['business_completion_checks'] = completion_report['checks']
                    except (OSError, KeyError, ValueError):
                        result.update(status='failed', reason='Missing or invalid business completion interaction receipt')
                if name in submission_modes and result['status'] == 'passed':
                    mode = submission_modes[name]
                    try:
                        filename = 'listing-submission-' + mode + '-browser.json'
                        submission_report = json.loads((evidence / filename).read_text())
                        validate_submission_report(
                            submission_report,
                            receipt['source_hashes']['commerce/web/workbench.sources.json'],
                            mode,
                        )
                        receipt['submission_' + mode + '_checks'] = submission_report['checkDetails']
                    except (OSError, KeyError, ValueError):
                        result.update(status='failed', reason='Missing or invalid ' + mode + ' submission interaction receipt')
            results[name] = result
            receipt['commands'].append(result)
            print(name + ': ' + result['status'] + ' (exit ' + str(result['exit_code']) + ', ' + str(result['duration_seconds']) + 's)', flush=True)
            write_json(run_dir / 'receipt.json', receipt)
        receipt['source_drift'] = changed_files(receipt['source_hashes'], source_hashes(ROOT))
        if (evidence / 'python-unit.json').is_file():
            receipt['python_tests'] = json.loads((evidence / 'python-unit.json').read_text())
        if (evidence / 'browser-results.json').is_file():
            b = json.loads((evidence / 'browser-results.json').read_text())
            receipt['browser_summary'] = {'completed': b.get('completed') is True,
                                          'requirements_passed': sum(r.get('passed') is True for r in b.get('requirements', [])),
                                          'requirements_total': len(b.get('requirements', [])), 'fatal': b.get('fatal')}
        denials = work / 'network-denials.jsonl'
        if denials.exists():
            shutil.copyfile(denials, run_dir / 'network-denials.jsonl')
            receipt['unexpected_network_denials'] = len(denials.read_text().splitlines())
        good = all(results[g]['status'] == 'passed' for g in receipt['required_gates'])
        good = good and not receipt['source_drift'] and not receipt.get('unexpected_network_denials')
        receipt.update(verification_status='passed' if good else 'failed', exit_code=0 if good else 1)
    except KeyboardInterrupt:
        receipt.update(verification_status='interrupted', exit_code=130)
    except Exception as error:
        receipt.update(verification_status='blocked', error=type(error).__name__ + ': ' + str(error), exit_code=1)
        (run_dir / 'orchestrator.log').write_text(type(error).__name__ + ': ' + str(error) + '\n')
    finally:
        # Unique mkdtemp paths created by this invocation; never scan/delete peers.
        try:
            shutil.rmtree(work)
            shutil.rmtree(temp_root)
            receipt['scratch_cleaned'] = True
        except OSError:
            receipt.update(scratch_cleaned=False, verification_status='failed', exit_code=1)
        receipt.update(status='awaiting_review', finished_at=datetime.now(timezone.utc).isoformat(),
                       duration_seconds=round(time.monotonic() - started, 3))
        completed = {c['id'] for c in receipt['commands']}
        receipt['not_run'] = [g for g in receipt['required_gates'] if g not in completed]
        write_json(run_dir / 'receipt.json', receipt)
        write_json(OUTPUT / 'latest.json', receipt)
        (OUTPUT / 'report.md').write_text(report_markdown(receipt))
        print('Verification ' + receipt['verification_status'] + '; receipt: ' + receipt['receipt_path'], flush=True)
    return receipt['exit_code']


if __name__ == '__main__':
    raise SystemExit(main())
