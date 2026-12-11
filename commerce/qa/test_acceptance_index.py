"""The acceptance index must keep engineering evidence separate from external signoff."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from acceptance_index import AcceptanceIndex, definitions
from commerce_core import Core
from live_connections import LiveConnections, now
from test_live_connections import SECRET, batch
from verification_scope import required_gate_ids, source_fingerprint, source_hashes

ROOT = Path(__file__).resolve().parents[2]


def service(stability=None):
    value = stability or {
        'status': 'not_started_or_unavailable',
        'formal_acceptance': False,
    }
    return SimpleNamespace(
        collections=SimpleNamespace(endurance_status=lambda: value)
    )


def receipt(status='passed', root=ROOT):
    gates = required_gate_ids('full')
    manifest = source_hashes(root)
    return {
        'run_id': '20261130T000000Z-acceptance',
        'profile': 'full',
        'verification_status': status,
        'required_gates': gates,
        'commands': [{'id': name, 'status': 'passed', 'exit_code': 0} for name in gates],
        'exit_code': 0,
        'source_hashes': manifest,
        'source_fingerprint_sha256': source_fingerprint(manifest),
        'python_tests': {'tests_run': 10, 'modules': ['a', 'b']},
        'frontend_tests': {'tests': 20},
        'source_drift': [],
        'not_run': [],
        'unexpected_network_denials': 0,
        'scratch_cleaned': True,
        'finished_at': '2026-11-30T00:00:00+00:00',
    }


class AcceptanceIndexTests(unittest.TestCase):
    def test_unbound_ozon_acceptance_stays_in_history_without_counting(self):
        with tempfile.TemporaryDirectory() as folder:
            app = service()
            app.core = Core(Path(folder) / 'commerce.sqlite')
            index = AcceptanceIndex(app, root=ROOT)
            recorded = index.record(
                requirement_id='B02', lane='shop', status='accepted',
                reviewer='Synthetic owner', observed_at=now(), valid_until=None,
                scope={'platform': 'ozon', 'store_ref': 'old-store-label', 'market': 'RU',
                       'object_ref': 'old-30-day-window', 'environment': 'read-only'},
                source_ref='synthetic:historical-export', source_sha256='a' * 64,
                limitations=[], note='Previously checked snapshot', confirmed=True,
                idempotency_key='synthetic-unbound',
            )
            self.assertFalse(recorded['counts_for_external_signoff'])
            result = index.get()
            self.assertEqual(result['summary']['external_signoff_recorded'], 0)
            row = next(row for row in result['requirements'] if row['id'] == 'B02')
            self.assertEqual(row['external_signoff'], 'stale_live_scope')
            self.assertEqual(row['external_records'][0]['id'], recorded['record']['id'])

    def test_ozon_acceptance_follows_both_current_confirmed_snapshots(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            app = service()
            app.core = Core(path / 'commerce.sqlite')
            app.live = LiveConnections(app.core, path)
            app.live.configure({'fulfillment_modes': ['OGL'], 'ozon_client_id': '123456',
                                'ozon_api_key': SECRET})
            cfg = app.live.config()
            connection = cfg['connection_id']
            for kind in ('orders', 'stock'):
                app.live._publish(connection, kind, batch(kind), cfg, False)
            index = AcceptanceIndex(app, root=ROOT)

            def record(key):
                scope_package = json.loads(app.live.scope_review()['content'])
                return index.record(
                    requirement_id='B02', lane='shop', status='accepted',
                    reviewer='Synthetic owner', observed_at=now(), valid_until=None,
                    scope={**scope_package['acceptance_scope']['scope'], 'environment': 'read-only'},
                    source_ref='synthetic:current-export', source_sha256='b' * 64,
                    limitations=[], note='Checked against current synthetic package',
                    confirmed=True, idempotency_key=key,
                )

            def confirm():
                app.live.configure({
                    'orders_scope_confirmed': True, 'stock_basis': 'present_minus_reserved',
                    'basis_confirmed': True,
                    'expected_orders_sha256': app.live.snapshot(connection, 'orders')['sha256'],
                    'expected_stock_sha256': app.live.snapshot(connection, 'stock')['sha256'],
                })

            def current():
                result = index.get()
                row = next(row for row in result['requirements'] if row['id'] == 'B02')
                return (row['external_signoff'], result['summary']['external_signoff_recorded'],
                        [item['id'] for item in row['external_records']])

            self.assertFalse(record('unconfirmed')['counts_for_external_signoff'])
            confirm()
            accepted = record('initial')
            self.assertTrue(accepted['counts_for_external_signoff'])
            self.assertEqual(current()[:2], ('recorded_accepted', 1))

            # Routine order/stock row refreshes keep policy-bound B02 acceptance valid.
            for kind in ('orders', 'stock'):
                with self.subTest(routine=kind):
                    app.live._publish(connection, kind, batch(kind, value=21, posting='SYN-2'), cfg, False)
                    self.assertEqual(current()[:2], ('recorded_accepted', 1))

            # Structural drift (new stock fulfillment type or changed order coverage window) invalidates B02.
            drifted_stock = batch('stock', value=21)
            drifted_stock['records'][0]['stocks'].append({'type': 'fbo', 'present': 5, 'reserved': 0, 'sku': '124'})
            app.live._publish(connection, 'stock', drifted_stock, cfg, False)
            self.assertEqual(current()[:2], ('stale_live_scope', 0))
            self.assertIn(accepted['record']['id'], current()[2])
            confirm()
            self.assertEqual(current()[:2], ('stale_live_scope', 0))
            self.assertTrue(record('refreshed-stock')['counts_for_external_signoff'])
            self.assertEqual(current()[:2], ('recorded_accepted', 1))

            app.live.configure({
                'stock_basis': 'present_is_available', 'basis_confirmed': True,
                'expected_stock_sha256': app.live.snapshot(connection, 'stock')['sha256'],
            })
            self.assertEqual(current()[:2], ('stale_live_scope', 0))
            self.assertTrue(record('new-stock-basis')['counts_for_external_signoff'])
            app.live.configure({'ozon_client_id': '654321'})
            self.assertEqual(current()[:2], ('stale_live_scope', 0))

    def test_index_contains_all_42_requirements_and_group_counts(self):
        value = AcceptanceIndex(service(), root=ROOT).get()
        self.assertEqual(value['schema'], 'commerce-acceptance-index-v1')
        self.assertTrue(value['read_only'])
        self.assertFalse(value['actions_enabled'])
        self.assertFalse(value['external_execution_allowed'])
        self.assertEqual(value['source']['requirements_total'], 42)
        self.assertEqual(len({row['id'] for row in value['requirements']}), 42)
        self.assertEqual(value['source']['group_counts'], {
            'business': 12,
            'automation': 8,
            'interface': 8,
            'capabilities': 8,
            'operations': 6,
        })
        self.assertEqual(value['summary']['local_evidence_linked'], 42)
        self.assertEqual(value['summary']['external_signoff_recorded'], 0)
        self.assertEqual(value['summary']['external_signoff_pending'], 42)

    def test_requirement_evidence_links_and_external_boundaries_are_explicit(self):
        value = AcceptanceIndex(service(), root=ROOT).get()
        rows = {row['id']: row for row in value['requirements']}
        b02 = rows['B02']
        self.assertIn('OGL 30 天', b02['external_boundary'])
        self.assertIn('present − reserved', b02['external_boundary'])
        self.assertTrue(b02['local_evidence_present'])
        self.assertTrue(all(link['exists'] for link in b02['evidence_links']))
        b11 = rows['B11']
        self.assertIn('真实 Ozon 写入', b11['external_boundary'])
        self.assertGreaterEqual(
            {link['path'] for link in b11['evidence_links']},
            {
                'commerce/listing_submissions.py',
                'commerce/qa/test_listing_submissions.py',
                'commerce/qa/listing_submission_checks.mjs',
            },
        )
        self.assertEqual(value['external_lanes'][0]['status'], 'needs_external_evidence')

    def test_engineering_receipt_is_bound_and_not_promoted_to_external_signoff(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'latest.json'
            path.write_text(json.dumps(receipt()), encoding='utf-8')
            with patch.dict(os.environ, {'COMMERCE_ACCEPTANCE_RECEIPT': str(path)}):
                value = AcceptanceIndex(
                    service({'status': 'passed', 'formal_acceptance': True}),
                    root=ROOT,
                ).get()
        self.assertEqual(value['engineering']['status'], 'fixture_passed')
        self.assertTrue(value['engineering']['synthetic'])
        self.assertEqual(value['engineering']['passed_gates'], len(required_gate_ids('full')))
        self.assertEqual(value['engineering']['source_binding']['status'], 'matched')
        self.assertTrue(value['stability']['formal_acceptance'])
        self.assertEqual(value['summary']['external_signoff_recorded'], 0)
        self.assertEqual(value['summary']['external_signoff_pending'], 42)

    def test_source_addition_modification_and_removal_make_a_passed_receipt_historical(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'commerce' / 'scope.py'
            source.parent.mkdir()
            source.write_text('NAME = "original"\n')
            extra = source.with_name('added.py')
            target = root / '.local/agent-team/builder/latest.json'
            target.parent.mkdir(parents=True)
            target.write_text(json.dumps(receipt(root=root)))
            index = AcceptanceIndex(service(), root=root)

            def observed():
                return index._receipt(evidence_paths={'commerce/scope.py'})

            initial = observed()
            self.assertEqual(initial['status'], 'passed')
            self.assertFalse(initial['synthetic'])
            source.write_text('NAME = "changed"\n')
            changed = observed()
            self.assertEqual(changed['status'], 'stale')
            self.assertEqual(changed['source_binding']['changed_evidence_paths'], ['commerce/scope.py'])
            self.assertEqual(changed['recorded_status'], 'passed')
            self.assertEqual(changed['sha256'], initial['sha256'])
            self.assertEqual(changed['source_drift'], 0)
            source.write_text('NAME = "original"\n')
            extra.write_text('NAME = "added"\n')
            self.assertEqual(observed()['status'], 'stale')
            self.assertEqual(observed()['source_binding']['changed_evidence_paths'], [])
            source.unlink()
            self.assertEqual(observed()['source_binding']['changed_files'], 2)
            self.assertEqual(observed()['status'], 'stale')
            extra.unlink()
            source.write_text('NAME = "original"\n')
            self.assertEqual(observed()['status'], 'passed')

    def test_unbound_corrupt_and_incomplete_receipts_do_not_prove_the_current_sources(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'Makefile').write_text('all:\n')
            path = root / '.local/agent-team/builder/latest.json'
            path.parent.mkdir(parents=True)
            index = AcceptanceIndex(service(), root=root)
            value = receipt(root=root)
            manifest = value.pop('source_hashes')
            fingerprint = value.pop('source_fingerprint_sha256')
            path.write_text(json.dumps(value))
            self.assertEqual(index._receipt()['status'], 'unbound')

            path.write_text(json.dumps({**value, 'source_hashes': manifest, 'source_fingerprint_sha256': '0' * 64}))
            self.assertEqual(index._receipt()['status'], 'invalid')

            commands = [*value['commands'][:-1], value['commands'][0]]
            path.write_text(json.dumps({**value, 'source_hashes': manifest, 'source_fingerprint_sha256': fingerprint,
                                       'commands': commands}))
            self.assertEqual(index._receipt()['status'], 'incomplete')

    def test_invalid_receipt_is_unknown_not_a_success(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'latest.json'
            path.write_text('{"verification_status":"passed"}', encoding='utf-8')
            with patch.dict(os.environ, {'COMMERCE_ACCEPTANCE_RECEIPT': str(path)}):
                value = AcceptanceIndex(service(), root=ROOT).get()
        self.assertEqual(value['engineering']['status'], 'invalid')
        self.assertFalse(value['engineering']['available'])

    def test_handoff_export_is_a_blank_external_evidence_request(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'latest.json'
            path.write_text(json.dumps(receipt()), encoding='utf-8')
            with patch.dict(os.environ, {'COMMERCE_ACCEPTANCE_RECEIPT': str(path)}):
                value = AcceptanceIndex(service(), root=ROOT).export_handoff()
        self.assertEqual(value['schema'], 'commerce-external-acceptance-handoff-v1')
        self.assertEqual(value['handoff_status'], 'awaiting_external_evidence')
        self.assertFalse(value['export_is_evidence'])
        self.assertFalse(value['external_execution_allowed'])
        self.assertEqual(value['summary']['requirements_total'], 42)
        self.assertEqual(value['summary']['external_signoff_recorded'], 0)
        self.assertEqual(len(value['requirements']), 42)
        self.assertRegex(value['package_sha256'], r'^[a-f0-9]{64}$')
        b02 = next(row for row in value['requirements'] if row['id'] == 'B02')
        self.assertIn('OGL 30 天', b02['required_external_evidence'])
        self.assertTrue(b02['local_implementation_refs'])
        self.assertEqual(b02['return_record']['result'], None)
        self.assertEqual(b02['return_record']['reviewer'], '')
        self.assertFalse(b02['return_record']['confirmed'])
        serialized = json.dumps(value, ensure_ascii=False)
        self.assertNotIn('/Users/', serialized)
        self.assertNotIn('local_evidence', b02)

    def test_external_evidence_is_versioned_idempotent_and_changes_signoff(self):
        with tempfile.TemporaryDirectory() as folder:
            core = Core(Path(folder) / 'commerce.sqlite')
            service_value = SimpleNamespace(
                core=core,
                collections=SimpleNamespace(
                    endurance_status=lambda: {
                        'status': 'not_started_or_unavailable',
                        'formal_acceptance': False,
                    }
                ),
            )
            index = AcceptanceIndex(service_value, root=ROOT)
            args = {
                'requirement_id': 'B01',
                'lane': 'shop',
                'status': 'accepted',
                'reviewer': 'Synthetic responsible owner',
                'observed_at': '2026-11-30T01:00:00+00:00',
                'valid_until': '2099-12-31T00:00:00+00:00',
                'scope': {
                    'platform': 'ozon',
                    'store_ref': 'synthetic-store',
                    'market': 'RU',
                    'object_ref': 'synthetic-ogl-30d',
                    'environment': 'seller-backend-readonly',
                },
                'source_ref': 'synthetic:ozon-backend-export row 1',
                'source_sha256': 'a' * 64,
                'limitations': ['Synthetic fixture only'],
                'note': 'Synthetic owner checked the exact order range and stock basis.',
                'confirmed': True,
                'idempotency_key': 'synthetic-evidence-b01',
            }
            recorded = index.record(**args)
            self.assertEqual(recorded['schema'], 'commerce-acceptance-evidence-v1')
            self.assertEqual(recorded['external_signoff'], 'recorded_accepted')
            self.assertTrue(recorded['counts_for_external_signoff'])
            self.assertFalse(recorded['independently_verified'])
            replay = index.record(**args)
            self.assertEqual(replay['record']['id'], recorded['record']['id'])
            with self.assertRaisesRegex(ValueError, 'idempotency_conflict'):
                index.record(**{**args, 'note': 'Different request'})
            value = index.get()
            self.assertEqual(value['summary']['external_signoff_recorded'], 1)
            self.assertEqual(value['summary']['external_signoff_pending'], 41)
            self.assertEqual(value['summary']['external_requirements_with_records'], 1)
            self.assertEqual(value['summary']['external_records_total'], 1)
            self.assertEqual(next(row for row in value['requirements'] if row['id'] == 'B01')['external_signoff'], 'recorded_accepted')
            self.assertEqual(index.export_handoff()['summary']['external_signoff_recorded'], 1)
            rejected = index.record(**{
                **args,
                'status': 'rejected',
                'reviewer': 'Synthetic reviewer correction',
                'observed_at': '2026-12-01T01:00:00+00:00',
                'idempotency_key': 'synthetic-evidence-b01-correction',
            })
            self.assertEqual(rejected['external_signoff'], 'recorded_rejected')
            corrected = index.get()
            self.assertEqual(corrected['summary']['external_signoff_recorded'], 0)
            self.assertEqual(corrected['summary']['external_records_total'], 2)

    def test_external_evidence_expiry_and_stale_document_do_not_count(self):
        record = {
            'status': 'accepted',
            'document_sha256': 'current',
            'valid_until': '2000-01-01T00:00:00+00:00',
        }
        self.assertEqual(AcceptanceIndex._assessment(record, 'current'), 'expired')
        self.assertEqual(
            AcceptanceIndex._assessment({**record, 'valid_until': None}, 'changed'),
            'stale_requirement_version',
        )

    def test_per_requirement_sha_isolates_unrelated_prd_edits_and_supports_local_contract_lane(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            prd_rel = Path('docs/project-overview/产品需求规格说明书.md')
            (root / prd_rel.parent).mkdir(parents=True, exist_ok=True)
            original_prd = (ROOT / prd_rel).read_text(encoding='utf-8')
            (root / prd_rel).write_text(original_prd, encoding='utf-8')
            core = Core(root / 'commerce.sqlite')
            svc = SimpleNamespace(
                core=core,
                collections=SimpleNamespace(endurance_status=lambda: {'status': 'passed', 'formal_acceptance': True}),
            )
            index = AcceptanceIndex(svc, root=root)
            rec = index.record(
                requirement_id='U01', lane='local_contract', status='accepted',
                reviewer='Synthetic QA owner', observed_at='2026-12-11T00:00:00+00:00',
                valid_until=None,
                scope={'platform': '', 'store_ref': '', 'market': '', 'object_ref': 'make-verify-30-gates', 'environment': 'local-isolated'},
                source_ref='receipt:20261211', source_sha256='e' * 64,
                limitations=[], note='All 300 nav combos verified locally.',
                confirmed=True, idempotency_key='local-u01',
            )
            self.assertEqual(rec['external_signoff'], 'recorded_accepted')
            # Editing an unrelated requirement (B05) must NOT invalidate U01!
            edited_other = original_prd.replace('**B05', '**B05') + '\n<!-- unrelated footer note -->\n'
            (root / prd_rel).write_text(edited_other, encoding='utf-8')
            after_other = index.get()
            self.assertEqual(next(r for r in after_other['requirements'] if r['id'] == 'U01')['external_signoff'], 'recorded_accepted')
            # Editing U01's own title/acceptance MUST invalidate U01!
            import re
            edited_u01 = re.sub(r'(\*\*U01[ \t\u3000]+)', r'\1修订·', edited_other, count=1)
            self.assertNotEqual(edited_u01, edited_other)
            (root / prd_rel).write_text(edited_u01, encoding='utf-8')
            after_u01 = index.get()
            self.assertEqual(next(r for r in after_u01['requirements'] if r['id'] == 'U01')['external_signoff'], 'stale_requirement_version')

    def test_handoff_preview_and_atomic_batch_import(self):
        with tempfile.TemporaryDirectory() as folder:
            core = Core(Path(folder) / 'commerce.sqlite')
            service_value = SimpleNamespace(
                core=core,
                collections=SimpleNamespace(
                    endurance_status=lambda: {
                        'status': 'not_started_or_unavailable',
                        'formal_acceptance': False,
                    }
                ),
            )
            index = AcceptanceIndex(service_value, root=ROOT)
            document = index.export_handoff()
            blank = index.preview_handoff(document)
            self.assertFalse(blank['can_import'])
            self.assertEqual(blank['summary']['blank_records'], 42)
            b03 = next(row for row in document['requirements'] if row['id'] == 'B03')
            b03['return_record'] = {
                'lane': 'shop',
                'result': 'accepted',
                'reviewer': 'Synthetic research owner',
                'observed_at': '2026-11-30T01:00:00+00:00',
                'valid_until': '2099-12-31T00:00:00+00:00',
                'scope': {
                    'platform': 'ozon',
                    'store_ref': 'synthetic-store',
                    'market': 'RU',
                    'object_ref': 'synthetic-demand-window',
                    'environment': 'seller-backend-readonly',
                },
                'source_ref': 'synthetic:demand-window row 3',
                'source_sha256': 'c' * 64,
                'notes': 'Synthetic owner verified the demand window and counterexamples.',
                'limitations': ['Synthetic fixture only'],
                'confirmed': True,
            }
            preview = index.preview_handoff(document)
            self.assertTrue(preview['can_import'])
            self.assertTrue(preview['current_requirement_version'])
            self.assertEqual(preview['summary']['ready_records'], 1)
            self.assertEqual(preview['summary']['blank_records'], 41)
            imported = index.import_handoff(
                document,
                preview['preview_sha256'],
                'synthetic-handoff-import',
                True,
            )
            self.assertEqual(imported['schema'], 'commerce-acceptance-handoff-import-v1')
            self.assertEqual(imported['imported_count'], 1)
            self.assertEqual(imported['requirements'], ['B03'])
            self.assertFalse(imported['independently_verified'])
            replay = index.import_handoff(
                document,
                preview['preview_sha256'],
                'synthetic-handoff-import',
                True,
            )
            self.assertTrue(replay['replayed'])
            value = index.get()
            self.assertEqual(value['summary']['external_signoff_recorded'], 1)
            self.assertEqual(value['summary']['external_records_total'], 1)
            b04 = next(row for row in document['requirements'] if row['id'] == 'B04')
            b04['return_record'] = {**b03['return_record'], 'source_sha256': 'not-a-sha'}
            invalid = index.preview_handoff(document)
            self.assertFalse(invalid['can_import'])
            before = index.get()['summary']['external_records_total']
            with self.assertRaisesRegex(ValueError, 'records_invalid'):
                index.import_handoff(document, invalid['preview_sha256'], 'synthetic-invalid-batch', True)
            self.assertEqual(index.get()['summary']['external_records_total'], before)
            with self.assertRaisesRegex(ValueError, 'preview_changed'):
                index.import_handoff(document, preview['preview_sha256'], 'synthetic-stale-preview', True)

    def test_tool_definition_is_read_only(self):
        name, description, schema = definitions(
            lambda properties=None, required=None: {
                'type': 'object',
                'properties': properties or {},
                'required': required or [],
            },
            lambda: {'type': 'string'},
        )[0]
        self.assertEqual(name, 'commerce_acceptance_index')
        self.assertIn('只读', description)
        self.assertEqual(schema['properties'], {})
        export = definitions(
            lambda properties=None, required=None: {
                'type': 'object',
                'properties': properties or {},
                'required': required or [],
            },
            lambda: {'type': 'string'},
        )[1]
        self.assertEqual(export[0], 'commerce_acceptance_handoff_export')
        self.assertIn('不是验收', export[1])
        evidence = definitions(
            lambda properties=None, required=None: {
                'type': 'object',
                'properties': properties or {},
                'required': required or [],
            },
            lambda: {'type': 'string'},
        )[2]
        self.assertEqual(evidence[0], 'commerce_acceptance_evidence_record')
        self.assertIn('不代表独立核实', evidence[1])
        properties = evidence[2]['properties']
        self.assertEqual(properties['source_ref']['maxLength'], 2000)
        self.assertEqual(properties['note']['maxLength'], 2000)
        self.assertEqual(properties['limitations']['items']['maxLength'], 300)
        self.assertEqual(properties['source_sha256']['maxLength'], 64)
        all_definitions = definitions(
            lambda properties=None, required=None: {
                'type': 'object',
                'properties': properties or {},
                'required': required or [],
            },
            lambda: {'type': 'string'},
        )
        preview = next(row for row in all_definitions if row[0] == 'commerce_acceptance_handoff_preview')
        importer = next(row for row in all_definitions if row[0] == 'commerce_acceptance_handoff_import')
        self.assertIn('不写数据库', preview[1])
        self.assertIn('原子追加', importer[1])


if __name__ == '__main__':
    unittest.main()
