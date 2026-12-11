"""Release preparation must not write the public checkout or capture state."""
from pathlib import Path
import hashlib
import json
import struct
import subprocess
import tempfile,sys,unittest
import zlib
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from release_preflight import (
    OWNED,
    assessment,
    clean_install_evidence,
    dependency_inventory,
    limited_privacy_scan,
    optional_runtime_inventory,
    report,
    static_data_inventory,
)
from service import Commerce


class ReleasePreflight(unittest.TestCase):
 def setUp(self):
  self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)/'source';self.base=Path(self.temp.name)/'public'
  for p in (self.root/'commerce',self.base/'commerce'):p.mkdir(parents=True)
 def tearDown(self):self.temp.cleanup()
 def write(self,name,body):p=self.root/'commerce'/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(body);return p
 def test_transitive_missing_imports_block_release_without_copying(self):
  self.write('entry.py','from child import useful\n');self.write('child.py','import nested\nuseful=1\n');self.write('nested.py','value=1\n')
  r=report(self.root,self.base,['commerce/entry.py']);self.assertEqual(r['missing_base_dependencies_outside_owned_scope'],['commerce/child.py','commerce/nested.py']);self.assertFalse(r['publish_ready']);self.assertEqual(list((self.base/'commerce').iterdir()),[])
 def test_relative_package_and_cycle_resolve_once(self):
  self.write('entry.py','from pack import value\n');self.write('pack/__init__.py','from .child import value\n');self.write('pack/child.py','import entry\nvalue=1\n')
  r=report(self.root,self.base,['commerce/entry.py']);self.assertEqual(r['transitive_python_files_checked'],3)
 def test_present_dependencies_do_not_imply_privacy_or_install_acceptance(self):
  entry=self.write('entry.py','value=1\n');(self.base/'commerce/entry.py').write_bytes(entry.read_bytes());r=report(self.root,self.base,['commerce/entry.py'])
  self.assertEqual(r['status'],'needs_privacy_license_and_install_validation');self.assertFalse(r['publish_ready']);self.assertFalse(r['clean_install_verified']);self.assertEqual(r['planned_owned_files'],[]);self.assertEqual(r['public_source_privacy']['status'],'passed')
 def test_private_state_and_escape_are_never_selected(self):
  self.write('.local/private.py','private_fixture=True\n')
  for entry in ('../private.json','.commerce-state/config.json','/tmp/data.json','scripts/unregistered.py','commerce/.local/private.py'):
   with self.assertRaisesRegex(ValueError,'release_invalid_source_path'):report(self.root,self.base,[entry])

 def test_release_preflight_reads_registered_tooling_and_its_local_dependencies(self):
  flags = self.root/'scripts/verification/flags.py'
  flags.parent.mkdir(parents=True)
  flags.write_text('LOCKED = True\n')
  path = self.root/'scripts/verify.py'
  path.write_text('from verification.flags import LOCKED\n')
  result = report(self.root,self.base,['scripts/verify.py'])
  self.assertEqual(result['planned_owned_files'][0]['path'],'scripts/verify.py')
  self.assertEqual(result['missing_base_dependencies_outside_owned_scope'],['scripts/verification/flags.py'])
  self.assertFalse(result['publish_ready'])
 def test_symlink_source_is_not_followed_into_private_data(self):
  secret=Path(self.temp.name)/'private.py';secret.write_text('private_fixture=True');(self.root/'commerce/entry.py').symlink_to(secret)
  with self.assertRaisesRegex(ValueError,'symlink_rejected'):report(self.root,self.base,['commerce/entry.py'])

 def git(self,*args):
  return subprocess.run(['git','-C',str(self.base),*args],capture_output=True,text=True,check=True).stdout.strip()

 def test_assessment_reports_clean_public_revision_without_writing(self):
  entry=self.write('entry.py','value=1\n')
  (self.base/'commerce/entry.py').write_bytes(entry.read_bytes())
  self.git('init','-q');self.git('config','user.email','synthetic@example.invalid');self.git('config','user.name','Synthetic')
  self.git('add','commerce/entry.py');self.git('commit','-qm','synthetic baseline')
  before=self.git('status','--porcelain')
  value=assessment(self.root,self.base,['commerce/entry.py'])
  self.assertEqual(value['public_base_commit'],self.git('rev-parse','HEAD'))
  self.assertFalse(value['public_base_dirty'])
  self.assertEqual(value['public_source_privacy']['status'],'passed')
  self.assertEqual(value['safety'],{'public_checkout_written':False,'git_stage_or_commit':False,'network_or_push':False,'private_state_included':False})
  self.assertEqual(self.git('status','--porcelain'),before)

 def test_service_rejects_a_configured_missing_public_base(self):
  app=Commerce(Path(self.temp.name)/'state')
  try:
   (app.state/'config.json').write_text(json.dumps({'open_source_base':str(Path(self.temp.name)/'missing')}))
   with self.assertRaisesRegex(ValueError,'release_public_base_missing'):
    app.invoke('commerce_release_preflight_get',{},'test')
  finally:
   app.autonomy.stop()

 def test_release_preflight_tool_is_registered_read_only(self):
  import mcp_server
  from service import TOOLS
  self.assertIn('commerce_release_preflight_get',{item[0] for item in TOOLS})
  self.assertIn('commerce_release_preflight_get',mcp_server.CONTROL_READ_ONLY)

 def test_release_owned_scope_includes_the_resolved_runtime_modules(self):
  for name in (
   'commerce/evidence_packs.py',
   'commerce/object_search.py',
   'commerce/goal_trace.py',
   'commerce/ops_alerts.py',
   'commerce/experiment_ledger.py',
   'commerce/sop_library.py',
   'commerce/extension_runtime/__init__.py',
   'commerce/extension_runtime/contracts.py',
   'commerce/web/extensions-ui.js',
   'commerce/web/extensions-ui.css',
   'scripts/verify.py',
   'scripts/tests/test_verify.py',
   'commerce/workflow_plan.py',
   'commerce/workflow_schedule.py',
   'commerce/workflow_continuity.py',
   'commerce/workbench/src/operating-alert-handling.tsx',
   'commerce/workbench/src/experiment-ledger.tsx',
   'commerce/workbench/src/sop-library.tsx',
   'commerce/workbench/src/workflow-canvas.tsx',
   'commerce/workbench/src/adoption-types.ts',
   'commerce/qa/test_extension_runtime.py',
   'commerce/workbench/tests/extensions-ui.test.mjs',
   'commerce/qa/test_workflow_versions.py',
   'commerce/qa/test_workflow_schedule.py',
   'commerce/qa/test_workflow_continuity.py',
   'commerce/qa/test_order_fulfillment.py',
   'commerce/workbench/tests/order-fulfillment.test.mjs',
   'commerce/workbench/tests/workflow-graph.test.mjs',
   'commerce/qa/test_ops_alerts.py',
   'commerce/qa/test_experiment_ledger.py',
   'commerce/qa/test_sop_library.py',
   'commerce/acceptance_engineering.py',
   'commerce/acceptance_index.py',
   'commerce/channel_evidence.py',
   'commerce/delivery_intents.py',
   'commerce/fulfillment_ledger.py',
   'commerce/install_app.py',
   'commerce/model_evaluations.py',
   'commerce/product_identity_mapping.py',
   'commerce/protocol_negotiation.py',
   'commerce/source_privacy.py',
   'commerce/state_migration.py',
   'commerce/verification_scope.py',
   'commerce/workbench/src/acceptance-index-state.ts',
   'commerce/workbench/src/acceptance-index.css',
   'commerce/workbench/src/acceptance-page.tsx',
   'commerce/workbench/src/fulfillment-ledger.tsx',
   'commerce/workbench/src/listing-release-history.tsx',
   'commerce/workbench/src/model-evaluations.tsx',
   'commerce/workbench/src/ozon-wizard-calculation.tsx',
   'commerce/workbench/src/ozon-wizard-state.ts',
   'commerce/workbench/src/ozon-wizard.css',
   'commerce/workbench/src/ozon-wizard.tsx',
   'commerce/workbench/src/product-identity-status.ts',
   'commerce/workbench/src/system-page-loader.tsx',
   'commerce/workbench/src/system-pages.ts',
   'commerce/workbench/src/task-order-evidence.ts',
   'commerce/workbench/src/task-order-requirements.tsx',
   'scripts/check_project_overview.py',
   'scripts/tests/test_project_overview.py',
   'commerce/ozon_selection_preflight.py',
   'commerce/phone_screen.py',
   'commerce/trial_cost.py',
   'commerce/team_access.py',
   'commerce/optional-runtime.json',
   'commerce/OPTIONAL_RUNTIME.md',
   'commerce/workbench/licenses/DEPENDENCY_LICENSES.json',
  ):
   self.assertIn(name,OWNED)

 def test_limited_privacy_scan_reports_categories_without_values(self):
  self.write(
   'secret.py',
   'TOKEN = "' + 'Bearer ' + 'SYNTHETIC-SECRET-1234567890"\n'
   'HOME = "' + '/' + 'Users/synthetic-private-user/project"\n',
  )
  result = limited_privacy_scan(
   self.root,
   [{'path': 'commerce/secret.py'}],
  )
  self.assertEqual(result['status'], 'review_required')
  self.assertEqual(result['files_checked'], 1)
  self.assertEqual(
   result['findings'][0]['categories'],
   ['bearer_token', 'local_home_path'],
  )
  rendered = json.dumps(result)
  self.assertNotIn('SYNTHETIC-SECRET', rendered)
  self.assertNotIn('/' + 'Users/synthetic-private-user', rendered)

 def test_assessment_privacy_failure_keeps_release_blocked(self):
  entry = self.write(
   'entry.py',
   'TOKEN = "' + 'sk-' + 'SYNTHETICKEY1234567890"\n',
  )
  self.git('init', '-q')
  self.git('config', 'user.email', 'synthetic@example.invalid')
  self.git('config', 'user.name', 'Synthetic')
  (self.base / 'commerce/entry.py').write_bytes(b'VALUE = 1\n')
  self.git('add', 'commerce/entry.py')
  self.git('commit', '-qm', 'synthetic baseline')
  result = assessment(
   self.root,
   self.base,
   ['commerce/entry.py'],
  )
  self.assertEqual(result['status'], 'needs_privacy_review')
  self.assertEqual(
   result['privacy_limited_scan']['status'],
   'review_required',
  )
  self.assertFalse(result['publish_ready'])
  self.assertNotIn('SYNTHETICKEY', json.dumps(result))

 def test_dependency_inventory_flags_missing_project_license_and_lock_metadata(self):
  lock = {
   'lockfileVersion': 3,
   'packages': {
    '': {'name': 'synthetic'},
    'node_modules/with-license': {
     'version': '1.0.0',
     'license': 'MIT',
    },
    'node_modules/without-license': {'version': '2.0.0'},
   },
  }
  path = self.root / 'commerce/workbench/package-lock.json'
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_text(json.dumps(lock))
  (self.root / 'commerce/requirements.txt').write_text(
   'PyYAML==6.0.3\n'
  )
  (self.root / 'commerce/THIRD_PARTY_NOTICES.md').write_text(
   '# Synthetic notices\n'
  )
  result = dependency_inventory(self.root)
  self.assertEqual(result['status'], 'project_license_missing')
  self.assertEqual(result['project_license_files'], [])
  self.assertTrue(result['third_party_notice'])
  self.assertEqual(result['python_requirements'], ['PyYAML==6.0.3'])
  item = result['node_inventory'][0]
  self.assertEqual(item['packages'], 2)
  self.assertEqual(item['missing_license_metadata_count'], 1)
  self.assertEqual(
   item['missing_license_metadata'][0]['name'],
   'without-license',
  )
  self.assertFalse(result['legal_approval'])

 def test_exact_installed_license_evidence_resolves_missing_lock_metadata(self):
  lock = {
   'lockfileVersion': 3,
   'packages': {
    '': {'name': 'synthetic'},
    'node_modules/without-license': {'version': '2.0.0'},
   },
  }
  lock_path = self.root / 'commerce/workbench/package-lock.json'
  lock_path.parent.mkdir(parents=True, exist_ok=True)
  lock_path.write_text(json.dumps(lock))
  license_text = 'MIT License\nSynthetic fixture\n'
  license_path = self.root / 'commerce/workbench/node_modules/without-license/license'
  license_path.parent.mkdir(parents=True, exist_ok=True)
  license_path.write_text(license_text)
  digest = hashlib.sha256(license_text.encode()).hexdigest()
  evidence = self.root / 'commerce/workbench/licenses/DEPENDENCY_LICENSES.json'
  evidence.parent.mkdir(parents=True, exist_ok=True)
  evidence.write_text(json.dumps({
   'schema': 'commerce-node-license-evidence-v1',
   'packages': [{
    'package': 'without-license',
    'version': '2.0.0',
    'license': 'MIT',
    'license_file': 'node_modules/without-license/license',
    'license_sha256': digest,
    'reviewed': False,
   }],
  }))
  result = dependency_inventory(self.root)
  item = result['node_inventory'][0]
  self.assertEqual(result['node_license_evidence']['files_verified'], 1)
  self.assertEqual(item['license_evidence_resolved_count'], 1)
  self.assertEqual(item['license_evidence_unresolved_count'], 0)
  support = result['node_license_evidence']['packages'][0]
  self.assertTrue(support['hash_verified'])
  self.assertFalse(support['reviewed'])
  self.assertFalse(result['legal_approval'])
  evidence.write_text(json.dumps({
   'schema': 'commerce-node-license-evidence-v1',
   'packages': [],
  }))
  lock['packages']['node_modules/without-license']['license'] = 'MIT'
  lock_path.write_text(json.dumps(lock))
  clean = dependency_inventory(self.root)
  self.assertEqual(clean['node_license_evidence']['status'], 'not_required')
  self.assertEqual(clean['node_inventory'][0]['missing_license_metadata_count'], 0)

 def clean_install_receipt(self):
  files = {
   'commerce/workbench/package.json': '{"name":"synthetic"}\n',
   'commerce/workbench/package-lock.json': '{"lockfileVersion":3}\n',
   'commerce/workbench/map/package.json': '{"name":"synthetic-map"}\n',
   'commerce/workbench/map/package-lock.json': '{"lockfileVersion":3}\n',
   'commerce/requirements.txt': 'PyYAML==6.0.3\njsonschema==4.26.0\n',
   'scripts/clean_install_verify.py': '# synthetic verifier\n',
  }
  hashes = {}
  for relative, value in files.items():
   path = self.root / relative
   path.parent.mkdir(parents=True, exist_ok=True)
   path.write_text(value)
   hashes[relative] = hashlib.sha256(value.encode()).hexdigest()
  receipt = {
   'schema': 'commerce-clean-install-receipt-v1',
   'status': 'passed',
   'checked_at': '2026-11-29T00:00:00Z',
   'source_hashes': hashes,
   'project_files_written': False,
   'temporary_install_only': True,
   'network_used': True,
   'python_version': '3.14.2',
   'commands': [
    {'name': name, 'exit_code': 0}
    for name in (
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
    )
   ],
   'resolved_packages': {
    'workbench': {'react': 'temporary'},
    'map': {'three': 'temporary'},
    'python': {'PyYAML': '6.0.3', 'jsonschema': '4.26.0','attrs':'26.1.0',
               'jsonschema-specifications':'2025.9.1','referencing':'0.37.0','rpds-py':'2026.9.1'},
   },
   'clean_install_verified': True,
   'privacy_reviewed': False,
   'legal_reviewed': False,
   'release_approved': False,
  }
  path = self.root / '.local/release-clean-install/latest.json'
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_text(json.dumps(receipt))
  return path

 def test_clean_install_receipt_must_match_current_locked_sources(self):
  receipt = self.clean_install_receipt()
  result = clean_install_evidence(self.root)
  self.assertTrue(result['verified'])
  self.assertEqual(result['status'], 'passed')
  self.assertTrue(result['network_used'])
  self.assertIsNone(result['reason'])
  document = json.loads(receipt.read_text())
  document.update(status='running', clean_install_verified=False)
  receipt.write_text(json.dumps(document))
  running = clean_install_evidence(self.root)
  self.assertFalse(running['verified'])
  self.assertEqual(running['status'], 'invalid')
  receipt = self.clean_install_receipt()
  (self.root / 'commerce/workbench/package-lock.json').write_text(
   '{"lockfileVersion":3,"changed":true}\n'
  )
  stale = clean_install_evidence(self.root)
  self.assertFalse(stale['verified'])
  self.assertEqual(stale['status'], 'stale')
  self.assertEqual(stale['reason'], 'source_hashes_changed')
  receipt.unlink()
  missing = clean_install_evidence(self.root)
  self.assertFalse(missing['verified'])
  self.assertEqual(missing['reason'], 'receipt_missing')

 def test_clean_install_rejects_missing_native_build_and_dependency_checks(self):
  for omitted in ('workbench_esbuild_probe','map_esbuild_probe','python_requirements_check'):
   with self.subTest(omitted=omitted):
    receipt = self.clean_install_receipt()
    doc = json.loads(receipt.read_text())
    doc['commands'] = [row for row in doc['commands'] if row['name']!=omitted]
    receipt.write_text(json.dumps(doc))
    self.assertFalse(clean_install_evidence(self.root)['verified'])

 def test_clean_install_rejects_an_incomplete_python_distribution_inventory(self):
  receipt = self.clean_install_receipt()
  doc = json.loads(receipt.read_text())
  doc['resolved_packages']['python'].pop('rpds-py',None)
  receipt.write_text(json.dumps(doc))
  self.assertFalse(clean_install_evidence(self.root)['verified'])

 def test_clean_install_requires_conditional_python_package_when_applicable(self):
  receipt = self.clean_install_receipt()
  doc = json.loads(receipt.read_text())
  doc['python_version'] = '3.12.12'
  receipt.write_text(json.dumps(doc))
  self.assertFalse(clean_install_evidence(self.root)['verified'])
  doc['resolved_packages']['python']['typing-extensions'] = '4.16.0'
  receipt.write_text(json.dumps(doc))
  self.assertTrue(clean_install_evidence(self.root)['verified'])

 def test_static_media_inventory_hashes_only_public_review_candidates(self):
  media = self.root / 'commerce/web'
  media.mkdir(parents=True, exist_ok=True)
  def chunk(kind, data):
   return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xFFFFFFFF)
  def png(extra=b''):
   header = struct.pack('>IIBBBBB', 1, 1, 8, 2, 0, 0, 0)
   return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header) + extra + chunk(b'IEND', b'')
  preview = png()
  (media / 'preview.png').write_bytes(preview)
  (media / 'notes.txt').write_text('not media')
  private = self.root / '.local/private.png'
  private.parent.mkdir(parents=True, exist_ok=True)
  private.write_bytes(b'private-image')
  result = static_data_inventory(self.root)
  self.assertEqual(result['status'], 'inventory_present_review_pending')
  self.assertEqual([row['path'] for row in result['assets']], ['commerce/web/preview.png'])
  self.assertEqual(result['assets'][0]['bytes'], len(preview))
  self.assertEqual(result['assets'][0]['metadata']['status'], 'clean')
  self.assertTrue(result['metadata_checked'])
  self.assertEqual(result['metadata_status'], 'clean')
  self.assertFalse(result['metadata_reviewed'])
  self.assertFalse(result['rights_reviewed'])
  (media / 'text-metadata.png').write_bytes(png(chunk(b'tEXt', b'Author\x00synthetic')))
  metadata = static_data_inventory(self.root)
  self.assertEqual(metadata['status'], 'review_required')
  self.assertIn(
   'embedded_text_metadata',
   next(row for row in metadata['metadata_issues'] if row['path'].endswith('text-metadata.png'))['issues'],
  )
  (media / 'linked.png').symlink_to(private)
  rejected = static_data_inventory(self.root)
  self.assertEqual(rejected['status'], 'review_required')
  self.assertTrue(any(row['reason'] == 'symlink_rejected' for row in rejected['errors']))
  self.assertNotIn('.local/private.png', [row['path'] for row in rejected['assets']])

 def test_optional_runtime_manifest_rejects_bundled_private_artifacts(self):
  manifest = self.root / 'commerce/optional-runtime.json'
  manifest.parent.mkdir(parents=True, exist_ok=True)
  manifest.write_text(json.dumps({
   'schema': 'commerce-optional-runtime-v1',
   'reviewed': False,
   'components': [{
    'id': 'android-tools',
    'label': 'ADB and scrcpy',
    'distribution': 'private_not_distributed',
    'commands': ['adb'],
    'required_for': ['Android device control'],
    'private_references': ['.local/scrcpy/scrcpy-server'],
   }],
  }))
  private = self.root / '.local/scrcpy/scrcpy-server'
  private.parent.mkdir(parents=True, exist_ok=True)
  private.write_bytes(b'private-runtime')
  result = optional_runtime_inventory(self.root)
  self.assertEqual(result['status'], 'declared_not_bundled_review_pending')
  self.assertEqual(result['components'][0]['id'], 'android-tools')
  self.assertEqual(result['private_references_present'], ['.local/scrcpy/scrcpy-server'])
  self.assertFalse(result['human_reviewed'])
  bundled = self.root / 'commerce/runtime/scrcpy-server.jar'
  bundled.parent.mkdir(parents=True, exist_ok=True)
  bundled.write_bytes(b'private-runtime')
  rejected = optional_runtime_inventory(self.root)
  self.assertEqual(rejected['status'], 'review_required')
  self.assertEqual(rejected['prohibited_artifacts'], ['commerce/runtime/scrcpy-server.jar'])

 def test_transitive_missing_frontend_imports_block_release_without_copying(self):
  src = self.root / 'commerce/workbench/src'
  src.mkdir(parents=True)
  (src / 'entry.tsx').write_text("import { helper } from './helper';\nexport const x = helper;\n")
  (src / 'helper.ts').write_text("import './styles.css';\nexport const helper = 1;\n")
  (src / 'styles.css').write_text('.x { color: red; }\n')
  result = report(self.root, self.base, ['commerce/workbench/src/entry.tsx'])
  self.assertEqual(result['status'], 'blocked_missing_runtime_dependencies')
  self.assertEqual(result['transitive_frontend_files_checked'], 3)
  self.assertEqual(
   result['missing_base_dependencies_outside_owned_scope'],
   ['commerce/workbench/src/helper.ts', 'commerce/workbench/src/styles.css'],
  )
  self.assertFalse(result['publish_ready'])

 def test_frontend_symlink_dependency_is_rejected(self):
  src = self.root / 'commerce/workbench/src'
  src.mkdir(parents=True)
  secret = Path(self.temp.name) / 'private.ts'
  secret.write_text('export const secret = 1;\n')
  (src / 'entry.tsx').write_text("import { secret } from './linked';\nexport const x = secret;\n")
  (src / 'linked.ts').symlink_to(secret)
  with self.assertRaisesRegex(ValueError, 'release_source_symlink_rejected'):
   report(self.root, self.base, ['commerce/workbench/src/entry.tsx'])

 def test_limited_privacy_scan_ignores_regex_and_quote_literals_while_catching_paths(self):
  self.write('regex.py', "PAT = r'/Users/[A-Za-z0-9._-]+/'\nASSERT = \"'/Users/',\"\n")
  clean = limited_privacy_scan(self.root, [{'path': 'commerce/regex.py'}])
  self.assertEqual(clean['status'], 'limited_pattern_scan_passed')
  self.assertEqual(clean['findings'], [])
  self.write('leak.py', "A = '" + '/' + "Users/alice/work'\nB = '" + '/' + "home/bob'\n")
  caught = limited_privacy_scan(self.root, [{'path': 'commerce/leak.py'}])
  self.assertEqual(caught['status'], 'review_required')
  self.assertEqual(caught['findings'], [{'path': 'commerce/leak.py', 'categories': ['local_home_path']}])

 def test_owned_candidate_files_pass_limited_privacy_scan(self):
  repo_root = Path(__file__).resolve().parents[2]
  result = limited_privacy_scan(repo_root, [{'path': p} for p in OWNED])
  self.assertEqual(result['status'], 'limited_pattern_scan_passed', result['findings'])
  self.assertEqual(result['findings'], [])


if __name__=='__main__':unittest.main()
