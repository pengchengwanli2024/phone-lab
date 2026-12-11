"""Restore drill on synthetic state; no network, no real service, no live writes."""
from pathlib import Path
import hashlib
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service import Commerce
import backup_restore


def tree_digest(root):
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob('*')) if p.is_file()}


class BackupRestoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory();self.state = Path(self.tmp.name)
        self.app = Commerce(self.state)
        for index in range(3):
            self.app.core.invoke('commerce_task_create', {'kind': 'draft', 'idempotency_key': 'r' + str(index),
                                                         'input': {'title': 'row ' + str(index)}})
    def tearDown(self):
        self.app.autonomy.stop();self.app.agent_runtime.stop();self.tmp.cleanup()
    def guard(self):
        return patch.object(socket, 'create_connection', side_effect=AssertionError('network forbidden'))

    def test_a_recorded_backup_restores_and_serves_real_reads(self):
        self.assertEqual(self.app.operating_health.backup_now()['status'], 'backed_up')
        before = tree_digest(self.state / 'backups')
        live = backup_restore._counts(self.state / 'commerce.sqlite')
        with self.guard():
            receipt = backup_restore.drill(self.state)
        self.assertEqual(receipt['status'], 'passed', receipt.get('code'))
        self.assertEqual(receipt['scope'], 'database_only')
        self.assertFalse(receipt['live_state_written']);self.assertFalse(receipt['network_used'])
        self.assertEqual(set(receipt['restored_reads']), {'commerce_runtime_status', 'commerce_operating_loop_get',
                                                          'commerce_operating_health_get', 'commerce_task_list'})
        self.assertEqual(receipt['row_counts_match']['tasks'], True)
        self.assertEqual(backup_restore._counts(self.state / 'commerce.sqlite'), live)
        self.assertEqual(tree_digest(self.state / 'backups'), before, 'the backup itself must not change')

    def test_without_a_backup_the_drill_says_so_instead_of_passing(self):
        receipt = backup_restore.drill(self.state)
        self.assertEqual((receipt['status'], receipt['code']), ('unavailable', 'no_backup_recorded'))
        self.assertFalse(receipt['service_started'])

    def test_a_corrupt_backup_fails_the_drill(self):
        self.app.operating_health.backup_now()
        newest = backup_restore.backups(self.state)[0]
        newest.write_bytes(b'not a database')
        receipt = backup_restore.drill(self.state)
        self.assertEqual(receipt['status'], 'failed');self.assertEqual(receipt['code'], 'integrity')
        self.assertFalse(receipt['service_started'])

    def test_a_backup_outside_the_backup_folder_is_refused(self):
        outside = self.state / 'elsewhere.sqlite';outside.write_bytes(b'x')
        receipt = backup_restore.drill(self.state, backup=outside)
        self.assertEqual(receipt['status'], 'failed');self.assertEqual(receipt['code'], 'backup_path_not_allowed')

    def test_the_drill_result_is_recorded_privately_and_read_back(self):
        self.app.operating_health.backup_now()
        receipt = backup_restore.drill(self.state)
        saved = backup_restore.record(self.state, receipt)
        path = self.state / backup_restore.RECEIPT
        self.assertEqual(oct(path.stat().st_mode & 0o777), '0o600')
        self.assertEqual((saved['status'], saved['scope']), ('passed', 'database_only'))
        back = backup_restore.last_record(self.state)
        self.assertEqual((back['status'], back['backup']), ('passed', receipt['backup']))
        self.assertGreater(back['recorded_at'], 0)
        self.assertNotIn('restored_reads', back)

    def test_a_missing_or_broken_record_is_reported_not_assumed_good(self):
        self.assertIsNone(backup_restore.last_record(self.state))
        (self.state / backup_restore.RECEIPT).write_text('{not json')
        self.assertEqual(backup_restore.last_record(self.state), {'status': 'unreadable'})

    def test_only_auto_backups_are_considered_by_default(self):
        folder = self.state / 'backups';folder.mkdir(exist_ok=True)
        (folder / 'commerce-1700000000000000000.sqlite').write_bytes(b'manual')
        self.assertEqual(backup_restore.backups(self.state), [])
        self.assertEqual(len(backup_restore.backups(self.state, backup_restore.MANUAL)), 1)

    def test_service_backup_is_explicit_private_and_idempotent(self):
        with self.assertRaisesRegex(ValueError, 'explicit_confirmation'):
            self.app.invoke('commerce_backup_create', {
                'confirmed': False, 'idempotency_key': 'no-confirm'
            }, 'test')
        first = self.app.invoke('commerce_backup_create', {
            'confirmed': True, 'idempotency_key': 'backup-request'
        }, 'test')
        self.assertEqual((first['status'], first['command_status']), ('backed_up', 'completed'))
        path = self.state / 'backups' / first['file']
        self.assertTrue(path.is_file())
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        second = self.app.invoke('commerce_backup_create', {
            'confirmed': True, 'idempotency_key': 'backup-request'
        }, 'test')
        self.assertEqual((second['file'], second['command_key']), (first['file'], 'backup-request'))
        self.assertEqual(
            [item.name for item in backup_restore.backups(
                self.state, backup_restore.MANUAL
            )],
            [first['file']],
        )

    def test_service_restore_drill_reads_a_named_backup_and_records_result(self):
        created = self.app.invoke('commerce_backup_create', {
            'confirmed': True, 'idempotency_key': 'drill-source'
        }, 'test')
        before = tree_digest(self.state / 'backups')
        with self.guard():
            receipt = self.app.invoke('commerce_backup_restore_drill', {
                'backup_file': created['file'],
                'confirmed': True,
                'idempotency_key': 'drill-request',
            }, 'test')
        self.assertEqual(receipt['status'], 'passed', receipt)
        self.assertEqual(receipt['scope'], 'database_only')
        self.assertFalse(receipt['live_state_written'])
        self.assertFalse(receipt['network_used'])
        self.assertEqual(tree_digest(self.state / 'backups'), before)
        status = self.app.invoke('commerce_backup_status', {}, 'test')
        self.assertEqual(status['last_restore_drill']['status'], 'passed')
        self.assertEqual(status['last_restore_drill']['backup'], created['file'])
        self.assertFalse(status['credentials_knowledge_media_included'])
        self.assertFalse(status['full_private_asset_migration']['ui_execution'])

    def test_service_restore_rejects_unknown_filename_and_explains_no_backup(self):
        with self.assertRaisesRegex(ValueError, 'backup_file_invalid'):
            self.app.invoke('commerce_backup_restore_drill', {
                'backup_file': '../outside.sqlite',
                'confirmed': True,
                'idempotency_key': 'outside',
            }, 'test')
        result = self.app.invoke('commerce_backup_restore_drill', {
            'backup_file': '',
            'confirmed': True,
            'idempotency_key': 'no-backup',
        }, 'test')
        self.assertEqual((result['status'], result['code']), (
            'unavailable', 'no_backup_recorded'
        ))

    def test_backup_tools_have_expected_read_only_boundary(self):
        import mcp_server
        self.assertIn('commerce_backup_status', mcp_server.CONTROL_READ_ONLY)
        self.assertNotIn('commerce_backup_create', mcp_server.CONTROL_READ_ONLY)
        self.assertNotIn('commerce_backup_restore_drill', mcp_server.CONTROL_READ_ONLY)


if __name__ == '__main__':
    unittest.main()
