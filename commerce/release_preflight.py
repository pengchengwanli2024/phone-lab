"""Read-only incremental release dependency report; never stages or publishes.

Reports contain relative source names and hashes only. Source/configuration,
databases, screenshots and provider responses are never copied to the public
checkout. A report is not a privacy, license, install or release acceptance.
"""
import argparse
import ast
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import struct
import time
import zlib

import source_privacy

ROOT=Path(__file__).resolve().parents[1]
VERIFICATION_FILES = (
    'scripts/verify.py', 'scripts/tests/test_verify.py',
    'scripts/verification/dependencies.py', 'scripts/clean_install_verify.py',
    'scripts/check_project_overview.py', 'scripts/tests/test_project_overview.py',
)
OWNED=[
 'commerce/platform_connections/__init__.py','commerce/platform_connections/protocols.py','commerce/platform_connections/setup.py','commerce/platform_connections/diagnostics.py','commerce/manage.py',
 'commerce/pilot_bridge.py','commerce/release_preflight.py','commerce/web/platform-ui.js','commerce/web/platform-ui.css',
 'commerce/README.md','commerce/RUNNING.md','commerce/web/platform-setup.js','commerce/web/pilot-ui.js','commerce/web/pilot-ui.css','commerce/PLATFORMS.md','commerce/PILOTS.md',
 'commerce/service.py','commerce/server.py','commerce/mcp_server.py','commerce/mcp_disclosure.py','commerce/ui/build.py','commerce/web/app.js','commerce/web/style.css',
 'commerce/host_execution.py','commerce/settlement_reconciliation.py','commerce/usage_receipts.py','commerce/object_search.py','commerce/goal_trace.py',
 'commerce/ops_alerts.py','commerce/OPERATIONS_ALERTS.md',
 'commerce/experiment_ledger.py',
 'commerce/sop_library.py',
 'commerce/acceptance_engineering.py','commerce/acceptance_index.py','commerce/channel_evidence.py','commerce/delivery_intents.py','commerce/fulfillment_ledger.py','commerce/install_app.py','commerce/model_evaluations.py','commerce/product_identity_mapping.py','commerce/protocol_negotiation.py','commerce/source_privacy.py','commerce/state_migration.py','commerce/verification_scope.py',
 'commerce/extension_runtime/__init__.py','commerce/extension_runtime/contracts.py','commerce/extension_runtime/failure.py','commerce/extension_runtime/transport.py','commerce/extension_runtime/transport_worker.py','commerce/extension_runtime/validation.py','commerce/web/extensions-ui.js','commerce/web/extensions-ui.css',
 'commerce/qa/test_extension_runtime.py','commerce/qa/test_extension_failure.py','commerce/qa/test_extension_runtime_agents.py','commerce/qa/test_extension_runtime_cancellation.py','commerce/qa/test_extension_runtime_deadlines.py','commerce/qa/test_extension_runtime_media.py','commerce/qa/test_extension_runtime_network.py','commerce/qa/test_extension_runtime_output_contract.py','commerce/qa/test_extension_runtime_schedules.py','commerce/workbench/tests/extensions-ui.test.mjs',
 'commerce/team_access.py',
 'commerce/optional-runtime.json','commerce/OPTIONAL_RUNTIME.md','commerce/optional_plugins.py','commerce/feishu_longconn.py','commerce/market_profiles.py','commerce/marketplace_adapters.py','commerce/chrome_companion_bridge.py','commerce/m1_trial_cockpit.py','commerce/marketplace_settlement_import.py','commerce/compliance_vault.py','commerce/platform_oauth.py','commerce/north_star_kpis.py','commerce/phase5_alerts.py','commerce/canonical_catalog.py','commerce/warehouse_lots.py','commerce/channel_content_policy.py',
 'commerce/evidence_packs.py','commerce/ozon_selection_preflight.py','commerce/ozon_finance_guard.py','commerce/phone_screen.py','commerce/trial_cost.py',
 'commerce/listing_trial_handoff.py','commerce/product_source_scope.py',
 'commerce/backup_control.py','commerce/message_delivery.py','commerce/workbench/src/settlement-page.tsx','commerce/workbench/src/usage-page.tsx','commerce/workbench/src/routing-page.tsx','commerce/workbench/src/release-page.tsx','commerce/workbench/src/backup-page.tsx','commerce/workbench/src/delivery-page.tsx',
 'commerce/workbench/src/navigation.ts','commerce/workbench/src/product-stage-bar.tsx','commerce/workbench/src/hub-subtabs.tsx','commerce/workbench/src/adoption.css','commerce/workbench/src/adoption-errors.ts','commerce/workbench/src/adoption-types.ts','commerce/workbench/src/workflow-graph.ts','commerce/workbench/src/app.tsx','commerce/workbench/src/workspace-shell.css',
 'commerce/workbench/src/acceptance-index-state.ts','commerce/workbench/src/acceptance-index.css','commerce/workbench/src/acceptance-page.tsx','commerce/workbench/src/fulfillment-ledger.tsx','commerce/workbench/src/listing-release-history.tsx','commerce/workbench/src/model-evaluations.tsx','commerce/workbench/src/ozon-wizard-calculation.tsx','commerce/workbench/src/ozon-wizard-state.ts','commerce/workbench/src/ozon-wizard.css','commerce/workbench/src/ozon-wizard.tsx','commerce/workbench/src/product-identity-status.ts','commerce/workbench/src/system-page-loader.tsx','commerce/workbench/src/system-pages.ts','commerce/workbench/src/task-order-evidence.ts','commerce/workbench/src/task-order-requirements.tsx',
 'commerce/workflow_plan.py','commerce/workflow_schedule.py','commerce/workflow_continuity.py','commerce/workbench/src/goal-trace.tsx','commerce/workbench/src/workflow-canvas.tsx',
 'commerce/order_fulfillment.py', 'commerce/order_package_evidence.py',
 'commerce/workbench/src/order-fulfillment.tsx','commerce/workbench/src/order-package-evidence.tsx','commerce/workbench/src/order-fulfillment.css','commerce/workbench/src/order-imports.tsx',
 'commerce/workbench/src/store-workbench.tsx','commerce/workbench/src/operating-alert-state.ts','commerce/workbench/src/operating-alert-handling.tsx','commerce/workbench/src/operating-alert-evidence.tsx','commerce/workbench/src/operations-workbench.css',
 'commerce/workbench/src/experiment-ledger.tsx','commerce/workbench/src/experiment-ledger.css',
 'commerce/workbench/src/sop-library.tsx','commerce/workbench/src/sop-library.css',
 'commerce/workbench/src/team-access-page.tsx','commerce/workbench/src/team-access-page.css',
 'commerce/workbench/src/compliance-vault-panel.tsx','commerce/workbench/src/north-star-scorecard-panel.tsx','commerce/workbench/src/platform-oauth-status-panel.tsx','commerce/workbench/src/canonical-catalog-panel.tsx','commerce/workbench/src/warehouse-lots-panel.tsx',
 'commerce/qa/test_platform_connections.py','commerce/qa/test_platform_integrity.py','commerce/qa/test_platform_diagnostics.py','commerce/qa/test_pilot_bridge.py','commerce/qa/test_release_preflight.py',
 'commerce/qa/test_execution_routing_configuration.py','commerce/qa/test_message_delivery.py','commerce/qa/test_settlement_reconciliation.py','commerce/qa/test_usage_receipts.py','commerce/qa/test_object_search.py','commerce/qa/test_goal_trace.py','commerce/qa/test_order_fulfillment.py','commerce/workbench/tests/order-fulfillment.test.mjs','commerce/qa/test_workflow_versions.py','commerce/qa/test_workflow_schedule.py','commerce/qa/test_workflow_continuity.py','commerce/workbench/tests/workflow-graph.test.mjs','commerce/qa/modern_web_regression.mjs',
 'commerce/qa/test_ops_alerts.py','commerce/workbench/tests/operating-alert-handling.test.mjs','commerce/qa/test_experiment_ledger.py','commerce/workbench/tests/experiment-ledger.test.mjs','commerce/qa/test_sop_library.py','commerce/workbench/tests/sop-library.test.mjs',
 'commerce/qa/test_team_access.py','commerce/qa/team_access_ui.mjs',
 'commerce/workbench/tests/routing-page.test.mjs','commerce/workbench/tests/settlement-page.test.mjs','commerce/workbench/tests/usage-page.test.mjs','commerce/workbench/tests/release-page.test.mjs','commerce/workbench/tests/backup-page.test.mjs','commerce/workbench/tests/delivery-page.test.mjs',
 'commerce/workbench/tests/acceptance-index.test.mjs','commerce/workbench/tests/fulfillment-ledger.test.mjs','commerce/workbench/tests/model-evaluations.test.mjs','commerce/workbench/tests/ozon-wizard.test.mjs','commerce/workbench/tests/product-identity-status.test.mjs','commerce/workbench/tests/task-order-evidence.test.mjs',
 'commerce/workbench/tests/compliance-vault-panel.test.mjs','commerce/workbench/tests/north-star-scorecard-panel.test.mjs','commerce/workbench/tests/platform-oauth-status-panel.test.mjs','commerce/workbench/tests/canonical-catalog-panel.test.mjs','commerce/workbench/tests/warehouse-lots-panel.test.mjs',
 'commerce/qa/test_acceptance_index.py','commerce/qa/test_channel_evidence.py','commerce/qa/test_fulfillment_ledger.py','commerce/qa/test_install_app.py','commerce/qa/test_mcp_disclosure.py','commerce/qa/test_memory_evaluations.py','commerce/qa/test_model_evaluations.py','commerce/qa/test_ozon_finance_guard.py','commerce/qa/test_optional_plugins.py','commerce/qa/test_feishu_longconn.py','commerce/qa/test_market_profiles.py','commerce/qa/test_marketplace_adapters.py','commerce/qa/test_chrome_companion_bridge.py','commerce/qa/test_m1_trial_cockpit.py','commerce/qa/test_marketplace_settlement_import.py','commerce/qa/test_chrome_companion_installer.py','commerce/qa/test_compliance_vault.py','commerce/qa/test_platform_oauth.py','commerce/qa/test_north_star_kpis.py','commerce/qa/test_phase5_alerts.py','commerce/qa/test_phase5_wiring.py','commerce/qa/test_canonical_catalog.py','commerce/qa/test_warehouse_lots.py','commerce/qa/test_channel_content_policy.py','commerce/qa/test_phase6_wiring.py','commerce/qa/test_product_identity_mapping.py','commerce/qa/test_protocol_negotiation.py','commerce/qa/test_source_privacy.py','commerce/qa/test_state_migration.py',
 'commerce/chrome_companion/manifest.json','commerce/chrome_companion/content.js','commerce/chrome_companion/popup.html','commerce/chrome_companion/popup.js','commerce/chrome_companion/native_host.py','commerce/chrome_companion/install_native_host.py','commerce/chrome_companion/README.md',
 'commerce/qa/acceptance_index_ui.mjs','commerce/qa/fulfillment_ledger_ui.mjs','commerce/qa/message_delivery_ui.mjs','commerce/qa/model_evaluation_ui.mjs','commerce/qa/ozon_wizard_ui.mjs','commerce/qa/product_decision_ui.mjs','commerce/qa/product_identity_ui.mjs','commerce/qa/settlement_reconciliation_ui.mjs',
 'commerce/qa/fixture_platforms.py','commerce/qa/platform_ui.mjs','commerce/qa/harness_smoke.mjs',
 *VERIFICATION_FILES, 'commerce/requirements.txt',
 'commerce/workbench/licenses/DEPENDENCY_LICENSES.json','commerce/workbench/licenses/THIRD_PARTY_LICENSES.txt','commerce/THIRD_PARTY_NOTICES.md',
]
PRIVACY_PATTERNS = {
    'private_key_block': re.compile(
        r'-----BEGIN [A-Z ]*PRIVATE KEY-----'
    ),
    'bearer_token': re.compile(
        r'\bBearer\s+[A-Za-z0-9._~+/=-]{16,}',
        re.I,
    ),
    'openai_key': re.compile(r'\bsk-[A-Za-z0-9_-]{16,}'),
    'aws_access_key': re.compile(r'\bAKIA[0-9A-Z]{16}\b'),
    'github_token': re.compile(r'\bgh[pousr]_[A-Za-z0-9]{20,}\b'),
    'google_api_key': re.compile(r'\bAIza[0-9A-Za-z_-]{30,}\b'),
    'slack_token': re.compile(r'\bxox[baprs]-[A-Za-z0-9-]{10,}\b'),
    'local_home_path': re.compile(r'/(?:Users|home)/[A-Za-z0-9._-]+(?:/|\b)'),
}
CLEAN_INSTALL_SOURCE_FILES = (
    'commerce/workbench/package.json',
    'commerce/workbench/package-lock.json',
    'commerce/workbench/map/package.json',
    'commerce/workbench/map/package-lock.json',
    'commerce/requirements.txt',
    'scripts/clean_install_verify.py',
)
STATIC_MEDIA_ROOTS = ('commerce/web', 'commerce/ui', 'commerce/workbench/map', 'design')
RUNTIME_SCAN_ROOTS = (
    'commerce',
    'crawlers',
    'monitor',
    'ios',
    'android',
    'scrape',
    'network',
)
PROHIBITED_RUNTIME_NAMES = {
    'scrcpy-server',
    'scrcpy-server.jar',
}
PROHIBITED_RUNTIME_SUFFIXES = {
    '.apk',
    '.aab',
    '.ipa',
    '.jar',
    '.gguf',
    '.safetensors',
    '.onnx',
    '.ckpt',
    '.xctestrun',
    '.mobileprovision',
    '.p12',
}
STATIC_MEDIA_SUFFIXES = {
    '.png',
    '.jpg',
    '.jpeg',
    '.webp',
    '.gif',
    '.svg',
    '.mp4',
    '.webm',
    '.mp3',
    '.wav',
    '.woff',
    '.woff2',
    '.ttf',
}
SVG_METADATA_PATTERNS = {
    'script': re.compile(r'<\s*script(?:\s|>)', re.I),
    'foreign_object': re.compile(r'<\s*foreignObject(?:\s|>)', re.I),
    'external_reference': re.compile(
        r'(?:href|xlink:href)\s*=\s*["\']\s*(?:https?:)?//', re.I
    ),
    'external_url': re.compile(r'url\(\s*["\']?\s*(?:https?:)?//', re.I),
    'embedded_data': re.compile(r'(?:href|src)\s*=\s*["\']\s*data:', re.I),
    'event_handler': re.compile(r'\son[a-z]+\s*=', re.I),
    'entity_declaration': re.compile(r'<!ENTITY', re.I),
    'metadata_element': re.compile(r'<\s*metadata(?:\s|>)', re.I),
}
SAFE_EXIF_TAGS = {
    0x0100,
    0x0101,
    0x0102,
    0x0103,
    0x0106,
    0x0111,
    0x0112,
    0x0115,
    0x0116,
    0x0117,
    0x011A,
    0x011C,
    0x0128,
    0x0212,
    0x0213,
    0xA001,
    0xA002,
    0xA003,
}


def definitions(schema):
    return [
        (
            'commerce_release_preflight_get',
            '只读检查公开基线与当前候选的发布差异、缺失依赖及待验收项；不写公开副本、不暂存提交或推送',
            schema(),
        )
    ]


def fingerprint(path):return hashlib.sha256(path.read_bytes()).hexdigest()


def local_file(source_root,module):
 if not module:return None
 parts=module.split('.')
 if any(not p.isidentifier()for p in parts):return None
 for path in (source_root/Path(*parts).with_suffix('.py'),source_root/Path(*parts)/'__init__.py'):
  if path.is_file():
   if path.resolve()!=path:raise ValueError('release_source_symlink_rejected')
   return path
 return None


def dependencies(root,path):
 source_root=root/path.relative_to(root).parts[0]
 relative=path.relative_to(source_root);package=list(relative.parts[:-1]);found=set()
 for node in ast.walk(ast.parse(path.read_text())):
  names=[]
  if isinstance(node,ast.Import):names=[n.name for n in node.names]
  elif isinstance(node,ast.ImportFrom):
   prefix=package[:len(package)-node.level+1]if node.level else[]
   if node.module:prefix+=node.module.split('.')
   names=['.'.join(prefix)]if prefix else[]
   names+=['.'.join([*prefix,n.name])for n in node.names if n.name!='*']
  for name in names:
   file=local_file(source_root,name)
   if file:found.add(file)
 return found


FRONTEND_SUFFIXES = {'.ts', '.tsx', '.js', '.mjs', '.cjs', '.css'}
FRONTEND_EXTENSIONS = ('.ts', '.tsx', '.js', '.mjs', '.cjs', '.css', '.json')
FRONTEND_IMPORT_RE = re.compile(
    r"""(?:(?:import|export)\s+(?:[^'"]*?\s+from\s+)?|import\s*\(\s*)['"](\.[^'"]+)['"]"""
)
CSS_IMPORT_RE = re.compile(
    r"""@import\s+(?:url\(\s*)?['"](\.[^'"]+)['"]"""
)


def frontend_local_file(root, base_dir, specifier):
    raw = base_dir / specifier
    candidates = [raw]
    if not raw.suffix:
        candidates.extend(raw.with_suffix(ext) for ext in FRONTEND_EXTENSIONS)
        candidates.extend(
            raw / ('index' + ext) for ext in ('.ts', '.tsx', '.js', '.mjs')
        )
    for candidate in candidates:
        normalized = Path(os.path.normpath(candidate))
        if not normalized.is_relative_to(root):
            raise ValueError('release_invalid_source_path')
        if normalized.is_symlink():
            raise ValueError('release_source_symlink_rejected')
        if normalized.is_file():
            resolved = normalized.resolve()
            if resolved != normalized:
                raise ValueError('release_source_symlink_rejected')
            return resolved
    return None


def frontend_dependencies(root, path):
    text = path.read_text(encoding='utf-8', errors='ignore')
    pattern = CSS_IMPORT_RE if path.suffix == '.css' else FRONTEND_IMPORT_RE
    found = set()
    for specifier in pattern.findall(text):
        target = frontend_local_file(root, path.parent, specifier)
        if target:
            found.add(target)
    return found


def report(root,base,entries=OWNED):
 root=Path(root).resolve();base=Path(base).resolve();own=[];queue=[];seen=set();frontend_queue=[];frontend_seen=set()
 for name in entries:
  relative=Path(name)
  if (relative.is_absolute() or not relative.parts or any(part.startswith('.') for part in relative.parts)
      or (relative.parts[0]!='commerce' and relative.as_posix() not in VERIFICATION_FILES)):
   raise ValueError('release_invalid_source_path')
  path=root/relative
  if path.resolve()!=path:raise ValueError('release_source_symlink_rejected')
  if not path.is_file():raise ValueError('release_source_missing')
  published=base/relative
  if published.resolve()!=published:raise ValueError('release_public_symlink_rejected')
  sha=fingerprint(path)
  base_state=('same' if sha==fingerprint(published) else 'different') if published.is_file() else 'absent'
  own.append({'path':relative.as_posix(),'sha256':sha,'public_base_state':base_state})
  if path.suffix=='.py':queue.append(path)
  elif (len(relative.parts)>=3 and relative.parts[:2]==('commerce','workbench')
        and relative.parts[2] not in {'tests','node_modules'} and path.suffix in FRONTEND_SUFFIXES):
   frontend_queue.append(path)
 while queue:
  path=queue.pop()
  if path in seen:continue
  seen.add(path);queue.extend(dependencies(root,path)-seen)
 while frontend_queue:
  path=frontend_queue.pop()
  if path in frontend_seen:continue
  frontend_seen.add(path);frontend_queue.extend(frontend_dependencies(root,path)-frontend_seen)
 missing=sorted({p.relative_to(root).as_posix()for p in (seen|frontend_seen) if not(base/p.relative_to(root)).is_file()and p.relative_to(root).as_posix()not in entries})
 own_changed=[r for r in own if r['public_base_state']!='same']
 public_privacy=source_privacy.scan_public_sources(root)
 return {'schema':'commerce-release-preflight-v1','status':'blocked_missing_runtime_dependencies'if missing else 'needs_privacy_license_and_install_validation',
         'planned_owned_files':own_changed,'transitive_python_files_checked':len(seen),'transitive_frontend_files_checked':len(frontend_seen),'missing_base_dependencies_outside_owned_scope':missing,
         'public_checkout_written':False,'git_stage_or_commit':False,'network_or_push':False,'private_state_included':False,
         'privacy_scan':'review_required'if public_privacy['status']=='review_required'else'public_source_text_passed_candidate_scan_pending',
         'public_source_privacy':public_privacy,'license_review':'pending','static_data_and_optional_runtime_dependencies':'pending_separate_validation',
         'clean_install_verified':False,'publish_ready':False,'overall_project':'partial'}


def limited_privacy_scan(root, entries):
    """Report sensitive-pattern categories without returning matched values."""
    root = Path(root)
    findings = []
    checked = 0
    for entry in entries:
        relative = entry['path']
        path = root / relative
        if (
            path.is_symlink()
            or not path.is_file()
            or path.stat().st_size > 2_000_000
            or path.suffix.lower()
            not in {
                '.md',
                '.py',
                '.js',
                '.mjs',
                '.cjs',
                '.ts',
                '.tsx',
                '.css',
                '.html',
                '.json',
                '.txt',
                '.yaml',
                '.yml',
                '.xml',
                '.toml',
                '.ps1',
                '.sh',
            }
        ):
            continue
        checked += 1
        text = path.read_text(encoding='utf-8', errors='ignore')
        categories = sorted(
            name for name, pattern in PRIVACY_PATTERNS.items() if pattern.search(text)
        )
        if categories:
            findings.append({'path': relative, 'categories': categories})
    return {
        'status': 'review_required' if findings else 'limited_pattern_scan_passed',
        'scope': 'candidate_owned_text_files_only',
        'files_checked': checked,
        'findings': findings,
        'values_returned': False,
        'independent_privacy_review': False,
        'history_or_binary_scan': False,
    }


def node_license_evidence(root):
    root = Path(root)
    relative = Path('commerce/workbench/licenses/DEPENDENCY_LICENSES.json')
    path = root / relative
    result = {
        'manifest': relative.as_posix(),
        'status': 'missing',
        'packages': [],
        'files_verified': 0,
        'errors': [],
        'independent_legal_approval': False,
    }
    if not path.is_file() or path.is_symlink():
        return result
    try:
        document = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, ValueError):
        result['status'] = 'invalid'
        result['errors'] = ['unreadable_evidence_manifest']
        return result
    rows = document.get('packages', [])
    if (
        document.get('schema') != 'commerce-node-license-evidence-v1'
        or type(rows) is not list
    ):
        result['status'] = 'invalid'
        result['errors'] = ['invalid_evidence_schema']
        return result
    packages = []
    for row in rows:
        if not isinstance(row, dict):
            result['errors'].append('invalid_package_entry')
            continue
        package = row.get('package')
        version = row.get('version')
        license_name = row.get('license')
        license_file = row.get('license_file')
        digest = row.get('license_sha256')
        if (
            not all(
                isinstance(value, str) and value
                for value in (package, version, license_name, license_file, digest)
            )
            or not re.fullmatch(r'node_modules/[A-Za-z0-9@._/-]+', license_file)
            or '..' in Path(license_file).parts
            or not re.fullmatch(r'[a-f0-9]{64}', digest)
        ):
            result['errors'].append('invalid_package_entry')
            continue
        installed = root / 'commerce/workbench' / license_file
        verified = False
        if installed.is_file() and not installed.is_symlink():
            try:
                verified = fingerprint(installed) == digest
            except OSError:
                verified = False
        if verified:
            result['files_verified'] += 1
        packages.append(
            {
                'package': package,
                'version': version,
                'license': license_name,
                'license_file': 'commerce/workbench/' + license_file,
                'license_sha256': digest,
                'hash_verified': verified,
                'notice': row.get('notice'),
                'source': row.get('source'),
                'reviewed': row.get('reviewed') is True,
            }
        )
    result['packages'] = packages
    result['status'] = 'not_required' if (not packages and not result['errors']) else 'present' if packages else 'invalid'
    return result


def clean_install_evidence(root, receipt_path=None):
    root = Path(root)
    path = (
        Path(receipt_path)
        if receipt_path is not None
        else root / '.local/release-clean-install/latest.json'
    )
    result = {
        'status': 'missing',
        'verified': False,
        'receipt_sha256': None,
        'checked_at': None,
        'network_used': None,
        'reason': 'receipt_missing',
    }
    if not path.is_file() or path.is_symlink():
        return result
    try:
        raw = path.read_bytes()
        document = json.loads(raw)
    except (OSError, UnicodeError, ValueError):
        result.update(status='invalid', reason='receipt_unreadable')
        return result
    if (
        not isinstance(document, dict)
        or document.get('schema') != 'commerce-clean-install-receipt-v1'
        or document.get('status') != 'passed'
        or document.get('clean_install_verified') is not True
        or document.get('project_files_written') is not False
        or document.get('temporary_install_only') is not True
        or document.get('release_approved') is not False
    ):
        result.update(status='invalid', reason='receipt_contract_invalid')
        return result
    expected = {}
    for relative in CLEAN_INSTALL_SOURCE_FILES:
        source = root / relative
        if source.is_symlink() or not source.is_file():
            result.update(status='invalid', reason='current_source_missing')
            return result
        expected[relative] = fingerprint(source)
    if document.get('source_hashes') != expected:
        result.update(status='stale', reason='source_hashes_changed')
        return result
    commands = document.get('commands')
    required_commands = {
        'workbench_npm_ci',
        'workbench_package_resolution',
        'workbench_esbuild_probe',
        'map_npm_ci',
        'map_package_resolution',
        'map_esbuild_probe',
        'python_venv',
        'python_requirements_install',
        'python_requirements_check',
        'python_import_versions',
    }
    if (
        type(commands) is not list
        or not all(isinstance(row, dict) and isinstance(row.get('name'), str)
                   and type(row.get('exit_code')) is int and row['exit_code'] == 0
                   for row in commands)
        or len({row['name'] for row in commands}) != len(commands)
        or not required_commands.issubset({row['name'] for row in commands})
    ):
        result.update(status='invalid', reason='receipt_commands_incomplete')
        return result
    packages = document.get('resolved_packages', {})
    if not isinstance(packages, dict) or not all(
        isinstance(packages.get(mode), dict) and packages[mode]
        for mode in ('workbench', 'map', 'python')
    ):
        result.update(status='invalid', reason='receipt_packages_incomplete')
        return result
    version = document.get('python_version', '')
    python_version = re.fullmatch(r'(\d{1,3})\.(\d{1,3})\.\d+[A-Za-z0-9.+-]*', version) if isinstance(version,str) else None
    if python_version is None:
        result.update(status='invalid', reason='receipt_interpreter_missing')
        return result
    python_required = {'PyYAML','jsonschema','attrs','jsonschema-specifications','referencing','rpds-py'}
    if tuple(map(int,python_version.groups())) < (3,13):
        python_required.add('typing-extensions')
    if not all(isinstance(packages['python'].get(name),str) and packages['python'][name].strip()
               for name in python_required):
        result.update(status='invalid', reason='receipt_packages_incomplete')
        return result
    result.update(
        status='passed',
        verified=True,
        receipt_sha256=hashlib.sha256(raw).hexdigest(),
        checked_at=document.get('checked_at'),
        network_used=document.get('network_used') is True,
        reason=None,
    )
    return result


def svg_metadata(path):
    try:
        text = path.read_text(encoding='utf-8', errors='strict')
    except (OSError, UnicodeError):
        return {
            'status': 'review_required',
            'metadata_chunks': [],
            'issues': ['svg_unreadable'],
        }
    issues = sorted(
        name for name, pattern in SVG_METADATA_PATTERNS.items() if pattern.search(text)
    )
    return {
        'status': 'review_required' if issues else 'clean',
        'metadata_chunks': [],
        'issues': issues,
    }


def exif_tags(data):
    if len(data) < 8 or data[:2] not in {b'II', b'MM'}:
        raise ValueError('invalid_exif')
    endian = '<' if data[:2] == b'II' else '>'
    if struct.unpack(endian + 'H', data[2:4])[0] != 42:
        raise ValueError('invalid_exif')
    def read_ifd(offset, depth=0):
        if depth > 3 or offset + 2 > len(data):
            raise ValueError('invalid_exif')
        count = struct.unpack(endian + 'H', data[offset : offset + 2])[0]
        if count > 1024 or offset + 2 + count * 12 > len(data):
            raise ValueError('invalid_exif')
        tags = set()
        for position in range(offset + 2, offset + 2 + count * 12, 12):
            tag = struct.unpack(endian + 'H', data[position : position + 2])[0]
            value_type = struct.unpack(
                endian + 'H', data[position + 2 : position + 4]
            )[0]
            value_count = struct.unpack(
                endian + 'I', data[position + 4 : position + 8]
            )[0]
            if tag == 0x8769:
                if value_type != 4 or value_count != 1:
                    raise ValueError('invalid_exif')
                child = struct.unpack(
                    endian + 'I', data[position + 8 : position + 12]
                )[0]
                tags.update(read_ifd(child, depth + 1))
            else:
                tags.add(tag)
        return tags

    return read_ifd(struct.unpack(endian + 'I', data[4:8])[0])


def png_metadata(path):
    metadata_chunks = []
    exif = []
    width = height = None
    try:
        with path.open('rb') as stream:
            if stream.read(8) != b'\x89PNG\r\n\x1a\n':
                raise ValueError('invalid_png')
            seen_header = seen_end = False
            while True:
                head = stream.read(8)
                if not head:
                    break
                if len(head) != 8:
                    raise ValueError('invalid_png')
                length, kind = struct.unpack('>I4s', head)
                if length > 32_000_000:
                    raise ValueError('invalid_png')
                data = stream.read(length)
                checksum = stream.read(4)
                if len(data) != length or len(checksum) != 4:
                    raise ValueError('invalid_png')
                expected = struct.unpack('>I', checksum)[0]
                actual = zlib.crc32(kind + data) & 0xFFFFFFFF
                if expected != actual:
                    raise ValueError('invalid_png')
                if kind == b'IHDR':
                    if length != 13 or seen_header:
                        raise ValueError('invalid_png')
                    width, height = struct.unpack('>II', data[:8])
                    seen_header = True
                if kind in {
                    b'tEXt',
                    b'zTXt',
                    b'iTXt',
                    b'eXIf',
                    b'iCCP',
                    b'pHYs',
                    b'sRGB',
                }:
                    metadata_chunks.append(kind.decode('latin1'))
                if kind == b'eXIf':
                    exif = sorted(exif_tags(data))
                if kind == b'IEND':
                    seen_end = True
                    break
            if not seen_header or not seen_end:
                raise ValueError('invalid_png')
    except (OSError, ValueError, struct.error):
        return {
            'status': 'review_required',
            'metadata_chunks': metadata_chunks,
            'issues': ['png_structure_or_metadata_invalid'],
        }
    issues = []
    if any(name in metadata_chunks for name in ('tEXt', 'zTXt', 'iTXt')):
        issues.append('embedded_text_metadata')
    if exif and any(tag not in SAFE_EXIF_TAGS for tag in exif):
        issues.append('nontechnical_exif_tags')
    technical = bool(exif) or any(
        name in metadata_chunks for name in ('iCCP', 'pHYs', 'sRGB')
    )
    return {
        'status': 'review_required'
        if issues
        else 'safe_technical_metadata'
        if technical
        else 'clean',
        'width': width,
        'height': height,
        'metadata_chunks': sorted(set(metadata_chunks)),
        'exif_tags': exif,
        'issues': issues,
    }


def static_data_inventory(root):
    root = Path(root).resolve()
    assets = []
    errors = []
    for name in STATIC_MEDIA_ROOTS:
        base = root / name
        if not base.is_dir():
            continue
        if base.is_symlink():
            errors.append({'root': name, 'reason': 'symlink_rejected'})
            continue
        for folder, dirs, files in os.walk(base, followlinks=False):
            path = Path(folder)
            for directory in list(dirs):
                child = path / directory
                if directory in {'node_modules', '.git', '__pycache__'}:
                    dirs.remove(directory)
                elif child.is_symlink():
                    dirs.remove(directory)
                    errors.append(
                        {
                            'path': child.relative_to(root).as_posix(),
                            'reason': 'symlink_rejected',
                        }
                    )
            for filename in sorted(files):
                child = path / filename
                if child.suffix.lower() not in STATIC_MEDIA_SUFFIXES:
                    continue
                if child.is_symlink():
                    errors.append(
                        {
                            'path': child.relative_to(root).as_posix(),
                            'reason': 'symlink_rejected',
                        }
                    )
                    continue
                try:
                    if child.suffix.lower() == '.png':
                        metadata = png_metadata(child)
                    elif child.suffix.lower() == '.svg':
                        metadata = svg_metadata(child)
                    else:
                        metadata = {
                            'status': 'unsupported_review_required',
                            'metadata_chunks': [],
                            'issues': ['metadata_format_unsupported'],
                        }
                    assets.append(
                        {
                            'path': child.relative_to(root).as_posix(),
                            'bytes': child.stat().st_size,
                            'sha256': fingerprint(child),
                            'review_required': True,
                            'metadata': metadata,
                        }
                    )
                except OSError:
                    errors.append(
                        {
                            'path': child.relative_to(root).as_posix(),
                            'reason': 'unreadable',
                        }
                    )
    assets.sort(key=lambda row: row['path'])
    metadata_issues = [
        {
            'path': row['path'],
            'status': row['metadata']['status'],
            'issues': row['metadata']['issues'],
        }
        for row in assets
        if row['metadata']['status'] in {
            'review_required',
            'unsupported_review_required',
        }
    ]
    metadata_clean = not metadata_issues and all(
        row['metadata']['status'] in {'clean', 'safe_technical_metadata'}
        for row in assets
    )
    return {
        'status': (
            'review_required'
            if errors or metadata_issues
            else 'inventory_present_review_pending'
            if assets
            else 'not_required_no_static_media'
        ),
        'assets': assets,
        'count': len(assets),
        'bytes': sum(row['bytes'] for row in assets),
        'errors': errors,
        'metadata_status': 'clean'
        if metadata_clean
        else 'review_required'
        if assets
        else 'not_applicable',
        'metadata_checked': bool(assets) and not metadata_issues,
        'metadata_issues': metadata_issues,
        'metadata_reviewed': False,
        'rights_reviewed': False,
        'optional_runtime_reviewed': False,
    }


def optional_runtime_inventory(root):
    root = Path(root).resolve()
    relative_manifest = Path('commerce/optional-runtime.json')
    manifest = root / relative_manifest
    result = {
        'status': 'missing',
        'manifest': relative_manifest.as_posix(),
        'manifest_sha256': None,
        'components': [],
        'required_commands_present': [],
        'required_commands_missing': [],
        'private_references_present': [],
        'prohibited_artifacts': [],
        'human_reviewed': False,
    }
    if not manifest.is_file() or manifest.is_symlink():
        return result
    try:
        raw = manifest.read_bytes()
        document = json.loads(raw)
    except (OSError, UnicodeError, ValueError):
        result.update(status='invalid', reason='runtime_manifest_unreadable')
        return result
    rows = document.get('components')
    if (
        document.get('schema') != 'commerce-optional-runtime-v1'
        or type(rows) is not list
        or not rows
    ):
        result.update(status='invalid', reason='runtime_manifest_schema_invalid')
        return result
    commands = {}
    ids = set()
    for row in rows:
        if not isinstance(row, dict):
            result.update(status='invalid', reason='runtime_component_invalid')
            return result
        ident = row.get('id')
        distribution = row.get('distribution')
        if (
            not isinstance(ident, str)
            or not re.fullmatch(r'[a-z0-9-]{2,80}', ident)
            or ident in ids
            or distribution
            not in {
                'external_required',
                'external_optional',
                'private_not_distributed',
            }
            or not isinstance(row.get('label'), str)
            or not isinstance(row.get('required_for'), list)
            or not isinstance(row.get('commands'), list)
            or not isinstance(row.get('private_references'), list)
        ):
            result.update(status='invalid', reason='runtime_component_invalid')
            return result
        ids.add(ident)
        for command in row['commands']:
            if not isinstance(command, str) or not re.fullmatch(
                r'[A-Za-z0-9._+-]{1,80}', command
            ):
                result.update(status='invalid', reason='runtime_command_invalid')
                return result
            commands.setdefault(command, []).append(
                (ident, distribution)
            )
        for reference in row['private_references']:
            path = Path(reference) if isinstance(reference, str) else None
            if (
                path is None
                or path.is_absolute()
                or '..' in path.parts
                or not (
                    reference == '.local'
                    or reference.startswith('.local/')
                    or reference == '.commerce-state'
                    or reference.startswith('ios/.build')
                )
            ):
                result.update(
                    status='invalid', reason='runtime_private_reference_invalid'
                )
                return result
            if (root / path).exists():
                result['private_references_present'].append(reference)
        result['components'].append(
            {
                'id': ident,
                'label': row['label'],
                'distribution': distribution,
                'required_for': row['required_for'],
            }
        )
    for command, owners in sorted(commands.items()):
        present = bool(shutil.which(command))
        if any(distribution == 'external_required' for _, distribution in owners):
            result[
                'required_commands_present'
                if present
                else 'required_commands_missing'
            ].append(command)
    for name in RUNTIME_SCAN_ROOTS:
        base = root / name
        if not base.is_dir() or base.is_symlink():
            continue
        for folder, dirs, files in os.walk(base, followlinks=False):
            path = Path(folder)
            dirs[:] = sorted(
                directory
                for directory in dirs
                if directory
                not in {
                    'node_modules',
                    '.git',
                    '__pycache__',
                    '.build',
                    '.local',
                }
                and not (path / directory).is_symlink()
            )
            for filename in files:
                child = path / filename
                if (
                    filename in PROHIBITED_RUNTIME_NAMES
                    or child.suffix.lower() in PROHIBITED_RUNTIME_SUFFIXES
                ):
                    result['prohibited_artifacts'].append(
                        child.relative_to(root).as_posix()
                    )
    result['prohibited_artifacts'].sort()
    result['manifest_sha256'] = hashlib.sha256(raw).hexdigest()
    result['status'] = (
        'review_required'
        if result['prohibited_artifacts']
        else 'declared_not_bundled_review_pending'
    )
    result['human_reviewed'] = document.get('reviewed') is True
    return result


def dependency_inventory(root):
    root = Path(root)
    manifests = [
        name
        for name in (
            'commerce/requirements.txt',
            'commerce/workbench/package.json',
            'commerce/workbench/package-lock.json',
            'commerce/workbench/map/package.json',
            'commerce/workbench/map/package-lock.json',
            'commerce/workbench/licenses/DEPENDENCY_LICENSES.json',
            'THIRD_PARTY_NOTICES.md',
        )
        if (root / name).is_file()
    ]
    project_licenses = [
        name
        for name in ('LICENSE', 'LICENSE.md', 'LICENSE.txt', 'COPYING')
        if (root / name).is_file()
    ]
    evidence = node_license_evidence(root)
    evidence_by_package = {
        (row['package'], row['version']): row for row in evidence['packages']
    }
    node = []
    for name in (
        'commerce/workbench/package-lock.json',
        'commerce/workbench/map/package-lock.json',
    ):
        path = root / name
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
            packages = data.get('packages', {})
            dependencies = [
                {'path': key or '.', 'version': value.get('version')}
                for key, value in packages.items()
                if key and isinstance(value, dict)
            ]
            missing = [
                {
                    'name': key.removeprefix('node_modules/'),
                    'version': value.get('version'),
                }
                for key, value in packages.items()
                if key
                and isinstance(value, dict)
                and not value.get('license')
            ]
            resolved = []
            unresolved = []
            for row in missing:
                support = evidence_by_package.get((row['name'], row.get('version')))
                if support:
                    resolved.append({**row, 'license_evidence': support})
                else:
                    unresolved.append(row)
            node.append(
                {
                    'manifest': name,
                    'lockfile_version': data.get('lockfileVersion'),
                    'packages': len(dependencies),
                    'license_metadata_present': len(dependencies) - len(missing),
                    'missing_license_metadata': missing[:100],
                    'missing_license_metadata_count': len(missing),
                    'license_evidence_resolved_count': len(resolved),
                    'license_evidence_unresolved_count': len(unresolved),
                    'license_evidence_unresolved': unresolved[:100],
                }
            )
        except (OSError, ValueError, TypeError):
            node.append(
                {
                    'manifest': name,
                    'error': 'unreadable_lockfile',
                }
            )
    requirements = []
    path = root / 'commerce/requirements.txt'
    if path.is_file():
        for line in path.read_text(encoding='utf-8').splitlines():
            value = line.strip()
            if value and not value.startswith('#'):
                requirements.append(value)
    return {
        'status': 'project_license_missing'
        if manifests and not project_licenses
        else 'inventory_present_review_pending'
        if manifests
        else 'unavailable',
        'manifests': manifests,
        'project_license_files': project_licenses,
        'third_party_notice': (
            root / 'commerce/THIRD_PARTY_NOTICES.md'
        ).is_file(),
        'node_license_evidence': evidence,
        'python_requirements': requirements,
        'node_inventory': node,
        'license_reviewed': False,
        'optional_runtime_reviewed': False,
        'legal_approval': False,
    }


def assessment(root, base, entries=OWNED, clean_install_receipt=None):
    """Return the read-only release assessment without creating an output file."""
    root = Path(root).resolve()
    base = Path(base).resolve()
    if not base.is_dir() or not (base / '.git').exists():
        raise ValueError('release_public_base_missing')
    try:
        head = subprocess.run(
            ['git', '-C', str(base), 'rev-parse', 'HEAD'],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        ).stdout.strip()
        dirty = subprocess.run(
            ['git', '--no-optional-locks', '-C', str(base), 'status', '--porcelain'],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        raise ValueError('release_public_base_unavailable') from None
    if not re.fullmatch(r'[a-f0-9]{40,64}', head):
        raise ValueError('release_public_base_unavailable')
    value = report(root, base, entries)
    privacy = limited_privacy_scan(root, value['planned_owned_files'])
    dependencies = dependency_inventory(root)
    clean_install = clean_install_evidence(root, clean_install_receipt)
    static_data = static_data_inventory(root)
    optional_runtime = optional_runtime_inventory(root)
    value.update(
        public_base_commit=head,
        public_base_dirty=bool(dirty.strip()),
        checked_at=time.time(),
        safety={
            'public_checkout_written': False,
            'git_stage_or_commit': False,
            'network_or_push': False,
            'private_state_included': False,
        },
        privacy_limited_scan=privacy,
        dependency_inventory=dependencies,
        clean_install_evidence=clean_install,
        static_data_inventory=static_data,
        optional_runtime_inventory=optional_runtime,
    )
    value['privacy_scan'] = privacy['status']
    public_privacy_required = value['public_source_privacy']['status'] == 'review_required'
    if public_privacy_required:
        value['privacy_scan'] = 'review_required'
    value['license_review'] = dependencies['status']
    value['static_data_and_optional_runtime_dependencies'] = (
        'review_required'
        if (
            static_data['status'] == 'review_required'
            or optional_runtime['status'] == 'review_required'
        )
        else 'inventory_and_runtime_declared_review_pending'
        if static_data['count'] and optional_runtime['components']
        else static_data['status']
    )
    if value['status'] != 'blocked_missing_runtime_dependencies':
        value['status'] = (
            'needs_privacy_review'
            if privacy['status'] == 'review_required' or public_privacy_required
            else 'needs_license_static_and_independent_review'
            if clean_install['verified']
            else 'needs_license_static_and_install_validation'
        )
    value['clean_install_verified'] = clean_install['verified']
    value['publish_ready'] = False
    return value


def main():
 parser=argparse.ArgumentParser();parser.add_argument('--base',type=Path,default=ROOT/'.local/open-source/phone-lab');parser.add_argument('--output',type=Path,default=ROOT/'.commerce-state/verification/platforms/release-preflight.json');args=parser.parse_args()
 base=args.base.resolve();out=args.output.resolve();private=ROOT/'.commerce-state/verification'
 if not base.is_dir()or not(base/'.git').exists():raise SystemExit('existing_public_git_checkout_required')
 if not out.is_relative_to(private.resolve()):raise SystemExit('private_verification_output_required')
 # No repository content or history is printed. Preserve dirty peer work.
 head=subprocess.run(['git','-C',str(base),'rev-parse','HEAD'],capture_output=True,text=True,check=True).stdout.strip()
 dirty=subprocess.run(['git','-C',str(base),'status','--porcelain'],capture_output=True,text=True,check=True).stdout
 value=report(ROOT,base);value.update(public_base_commit=head,public_base_dirty=bool(dirty.strip()))
 out.parent.mkdir(parents=True,exist_ok=True,mode=0o700);out.write_text(json.dumps(value,ensure_ascii=False,indent=2));out.chmod(0o600)
 print(json.dumps({k:value[k]for k in ('status','publish_ready','public_checkout_written','public_base_dirty')}|{'planned_owned_files':len(value['planned_owned_files']),'missing_dependencies':len(value['missing_base_dependencies_outside_owned_scope'])}))


if __name__=='__main__':main()
