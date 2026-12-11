"""Unattended-run health checks on an isolated state; no network."""
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service import Commerce


class OperatingHealthTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory();self.app = Commerce(self.tmp.name);self.health = self.app.operating_health
    def tearDown(self):
        self.app.autonomy.stop();self.tmp.cleanup()
    def check(self, ident, **kw):
        return next(c for c in self.health.get(**kw)['checks'] if c['id'] == ident)
    def backups(self):
        return sorted(p.name for p in (Path(self.tmp.name) / 'backups').glob('*.sqlite'))

    def test_stopped_worker_is_critical_and_a_live_heartbeat_is_ok(self):
        self.assertEqual(self.check('worker')['status'], 'critical')
        self.assertEqual(self.health.get()['status'], 'critical')
        self.app.autonomy.tick(collect=False)
        self.assertEqual(self.check('worker')['status'], 'ok')
        self.assertEqual(self.check('worker', at=time.time() + 600)['status'], 'critical')

    def test_background_fault_work_without_executor_and_unconfirmed_results_are_reported(self):
        self.assertEqual([self.check(i)['status'] for i in ('background', 'unassigned', 'unconfirmed')], ['ok', 'ok', 'ok'])
        self.app.capability_lifecycle._media_error = 'media_background_tick_failed'
        self.app.core.invoke('commerce_task_create', {'kind': 'draft', 'idempotency_key': 'parked', 'input': {'title': 'parked'}})
        with self.app.core.db() as db:
            db.execute("INSERT INTO agent_runs (id,idem,request,payload,status,created,updated) VALUES ('r','k','{}','{}','unknown',1,1)")
        self.assertEqual(self.check('background')['status'], 'critical');self.assertIn('媒体制作', self.check('background')['detail'])
        self.assertEqual((self.check('unassigned')['status'], self.check('unassigned')['target']), ('warning', 'tasks'))
        self.assertEqual(self.check('unconfirmed')['status'], 'warning')

    def test_an_outcome_the_operator_checked_and_closed_no_longer_counts(self):
        run = self.app.agent_runtime.create('合成事项', 'conductor', 'runtime', 'health-run', parameters={'demo': False})
        with self.app.core.db() as db:
            db.execute("UPDATE agent_runs SET status='unknown',result=? WHERE id=?", ('{"error":"agent_provider_outcome_unknown"}', run['id']))
        detail=self.check('unconfirmed')['detail']
        self.assertIn('宿主返回结果未知', detail)
        self.assertIn('不会自动重发', detail)
        item = self.app.invoke('commerce_attention_list', {}, 'test')['items'][0]
        self.app.invoke('commerce_attention_close', {'item_id': item['id']}, 'test')
        self.assertEqual(self.check('unconfirmed')['status'], 'ok')
        self.assertEqual(self.app.agent_runtime.get(run['id'])['status'], 'unknown')
        # The same request ending differently is a new outcome and counts again.
        with self.app.core.db() as db:
            db.execute("UPDATE agent_runs SET status='interrupted',result=? WHERE id=?", ('{"error":"agent_interrupted_no_automatic_resubmit"}', run['id']))
        detail=self.check('unconfirmed')['detail']
        self.assertIn('执行中断，禁止自动重发', detail)
        self.assertNotIn('问题正文', detail)

    def test_backup_name_collision_preserves_existing_file(self):
        from unittest.mock import patch
        stamp = 1234567890123456789
        with patch('operating_health.time.time_ns', return_value=stamp):
            self.assertEqual(self.health.backup_now()['status'], 'backed_up')
            path = self.health.state / 'backups' / f'auto-commerce-{stamp}.sqlite'
            original = path.read_bytes()
            self.assertEqual(self.health.backup_now()['status'], 'failed')
            self.assertEqual(path.read_bytes(), original)

    def test_a_failing_backup_is_retried_after_a_gap_not_on_every_tick(self):
        from unittest.mock import patch
        self.assertTrue(self.health.configure(True)['auto_backup'])
        attempts = []
        def failing(at=None):
            attempts.append(at)
            with self.app.core.db() as db:
                db.execute("UPDATE operating_health_settings SET last_error='operating_health_backup_failed' WHERE id=1")
            return {'status': 'failed', 'error': 'operating_health_backup_failed', 'scope': 'database_only'}
        with patch.object(type(self.health), 'backup_now', side_effect=failing):
            for _ in range(6):
                self.health.tick()
                if self.health._thread: self.health._thread.join(timeout=5)
        self.assertEqual(len(attempts), 1, 'one attempt, then wait instead of copying again every tick')
        self.assertEqual(self.check('backup')['status'], 'warning')
        # After the gap the same tick tries again.
        with patch.object(type(self.health), 'backup_now', side_effect=failing):
            self.health.tick(at=time.time() + 2 * 3600)
            if self.health._thread: self.health._thread.join(timeout=5)
        self.assertEqual(len(attempts), 2)

    def test_an_existing_settings_table_without_last_attempt_is_migrated(self):
        from types import SimpleNamespace
        from commerce_core import Core
        from operating_health import OperatingHealth
        with tempfile.TemporaryDirectory() as folder:
            core = Core(Path(folder) / 'old.sqlite')
            with core.db() as db:
                db.execute('CREATE TABLE operating_health_settings (id INTEGER PRIMARY KEY, auto_backup INTEGER NOT NULL, '
                           'last_backup REAL, last_error TEXT)')
                db.execute('INSERT INTO operating_health_settings VALUES (1,1,NULL,NULL)')
            health = OperatingHealth(SimpleNamespace(core=core, state=Path(folder)))
            with core.db() as db:
                columns = {r[1] for r in db.execute('PRAGMA table_info(operating_health_settings)')}
                row = db.execute('SELECT auto_backup,last_attempt FROM operating_health_settings WHERE id=1').fetchone()
            self.assertIn('last_attempt', columns)
            self.assertEqual((row[0], row[1]), (1, None))

    def test_restorability_is_reported_from_the_last_drill(self):
        def check():
            return next((c for c in self.health.get()['checks'] if c['id'] == 'restorable'), None)
        self.assertIsNone(check())
        self.app.operating_health.backup_now()
        self.assertEqual(check()['status'], 'warning')
        import backup_restore
        backup_restore.record(self.health.state, {'status': 'passed', 'scope': 'database_only'})
        self.assertEqual(check()['status'], 'ok')
        backup_restore.record(self.health.state, {'status': 'failed', 'code': 'integrity'})
        self.assertEqual(check()['status'], 'warning')
        self.assertIn('integrity', check()['detail'])
        import json
        path = self.health.state / backup_restore.RECEIPT
        value = json.loads(path.read_text())
        value.update(status='passed', recorded_at=time.time() - 9 * 86400)
        path.write_text(json.dumps(value))
        self.assertEqual(check()['status'], 'warning')
        self.assertIn('建议重跑', check()['detail'])

    def test_a_rate_limited_sales_read_is_explained_not_just_called_stale(self):
        from unittest.mock import patch
        live = {'configured': True, 'orders': {'fresh': True}, 'stock': {'fresh': True}, 'sales': {'fresh': False}}
        with patch.object(self.app.live, 'status', return_value=live), patch.object(self.app.live, 'sales_backoff', return_value=1500):
            detail = self.check('snapshots')['detail']
        self.assertIn('限流', detail);self.assertIn('25 分钟', detail);self.assertIn('没有运行中的自动同步计划', detail)
        live.update(sync_enabled=True, timer_running=True, stock={'fresh': False})
        with patch.object(self.app.live, 'status', return_value=live), patch.object(self.app.live, 'sales_backoff', return_value=61):
            detail = self.check('snapshots')['detail']
        self.assertIn('库存、销量', detail);self.assertIn('2 分钟', detail);self.assertIn('按同步计划再读', detail)
        live['stock']['fresh'] = True
        with patch.object(self.app.live, 'status', return_value=live), patch.object(self.app.live, 'sales_backoff', return_value=0):
            detail = self.check('snapshots')['detail']
        self.assertEqual(detail, '已过期或缺失：销量', 'no backoff means no invented reason')

    def test_unconnected_store_is_unknown_not_ok(self):
        self.assertEqual(self.check('snapshots')['status'], 'unknown')

    def test_completed_endurance_window_is_visible_without_becoming_business_acceptance(self):
        from unittest.mock import patch
        passed = {'status': 'passed', 'formal_acceptance': True, 'samples': 2864,
                  'elapsed_seconds': 86400.18, 'max_gap_seconds': 30.97, 'observation_errors': 0}
        with patch.object(self.app.collections, 'endurance_status', return_value=passed):
            check = self.check('stability')
            self.assertEqual((check['status'], check['target']), ('ok', 'intelligence'))
            self.assertIn('2864 个样本', check['detail'])
            self.assertIn('观察错误 0 次', check['detail'])
            self.assertFalse(self.health.get()['business_acceptance'])
        with patch.object(self.app.collections, 'endurance_status', return_value={
                **passed, 'status': 'in_progress', 'formal_acceptance': False, 'elapsed_seconds': 3600}):
            check = self.check('stability')
            self.assertEqual(check['status'], 'warning')
            self.assertIn('完整时长前不判通过', check['detail'])
        with patch.object(self.app.collections, 'endurance_status', return_value={
                **passed, 'status': 'invalidated_code_changed', 'formal_acceptance': False}):
            check = self.check('stability')
            self.assertEqual(check['status'], 'warning')
            self.assertIn('invalidated_code_changed', check['detail'])
        with patch.object(self.app.autonomy, 'status', return_value={'public_collection': {
                'enabled': True,
                'result': {'usgs': {'status': 'verified', 'error': None},
                           'eia-energy': {'status': 'failed', 'error': 'duplicate_conflict'}}}}):
            check = self.check('public_sources')
        self.assertEqual((check['status'], check['target']), ('warning', 'intelligence'))
        self.assertIn('EIA（发布方同一 ID 下出现不同内容）', check['detail'])
        self.assertIn('旧快照保留', check['detail'])

    def test_backup_is_off_by_default_and_reading_never_creates_one(self):
        value = self.health.get();self.health.tick(at=time.time() + 10 * 86400)
        self.assertFalse(value['auto_backup']);self.assertFalse(value['business_acceptance'])
        self.assertEqual(self.check('backup')['status'], 'warning');self.assertEqual(self.backups(), [])

    def test_backup_is_readable_and_retention_only_removes_its_own_files(self):
        folder = Path(self.tmp.name) / 'backups';folder.mkdir()
        manual = folder / 'commerce-1700000000000000000.sqlite';manual.write_bytes(b'manual');other = folder / 'notes.txt';other.write_text('keep')
        self.app.core.invoke('commerce_task_create', {'kind': 'draft', 'idempotency_key': 'row', 'input': {'title': 'row'}})
        for _ in range(9): self.assertEqual(self.health.backup_now()['status'], 'backed_up')
        names = self.backups()
        self.assertEqual(sum(n.startswith('auto-') for n in names), 7)
        self.assertTrue(manual.exists());self.assertTrue(other.exists())
        newest = max(folder.glob('auto-*.sqlite'), key=lambda p: p.stat().st_mtime)
        self.assertEqual(oct(newest.stat().st_mode & 0o777), '0o600')
        with sqlite3.connect(newest) as copy:
            self.assertEqual(copy.execute('SELECT count(*) FROM tasks').fetchone()[0], 1)
        self.assertEqual(self.check('backup')['status'], 'ok');self.assertEqual(self.health.get()['auto_backup_count'], 7)

    def test_stale_backup_warns_and_enabled_tick_runs_once_a_day(self):
        self.health.backup_now(at=time.time() - 5 * 86400)
        newest = max((Path(self.tmp.name) / 'backups').iterdir());old = time.time() - 5 * 86400;os.utime(newest, (old, old))
        self.assertEqual(self.check('backup')['status'], 'warning')
        self.assertTrue(self.health.configure(True)['auto_backup'])
        self.health.tick();self.health._thread.join(timeout=10)
        self.assertEqual(len(self.backups()), 2);self.assertEqual(self.check('backup')['status'], 'ok')
        self.health.tick()
        self.assertEqual(len(self.backups()), 2)
        with self.assertRaisesRegex(ValueError, 'operating_health_invalid_setting'): self.health.configure('yes')

    def test_failed_backup_is_recorded_and_leaves_no_partial_file(self):
        folder = Path(self.tmp.name) / 'backups';folder.mkdir();folder.chmod(0o500)
        try: self.assertEqual(self.health.backup_now()['status'], 'failed')
        finally: folder.chmod(0o700)
        self.assertEqual(self.backups(), []);self.assertIn('失败', self.check('backup')['detail'])

    def test_enabled_schedule_whose_latest_run_failed_warns_until_succeeded_or_disabled(self):
        import json
        self.assertEqual(self.check('background')['status'], 'ok')
        with self.app.core.db() as db:
            db.execute("INSERT INTO extension_runs VALUES ('run-fail','idem-1','ext-1','failed',?,1)",
                       (json.dumps({'id': 'run-fail', 'status': 'failed'}),))
            db.execute("INSERT INTO extension_schedules VALUES ('sched-1',1,1,?)",
                       (json.dumps({'id': 'sched-1', 'revision': 1, 'enabled': True, 'last_run_id': 'run-fail', 'error': None}),))
        check = self.check('background')
        self.assertEqual((check['status'], check['target']), ('warning', 'tasks'))
        self.assertIn('1 项已启用定时计划', check['detail'])
        # Disabling the schedule clears the warning; re-enabling with a succeeded latest run stays ok.
        with self.app.core.db() as db:
            db.execute("UPDATE extension_schedules SET enabled=0 WHERE id='sched-1'")
        self.assertEqual(self.check('background')['status'], 'ok')
        with self.app.core.db() as db:
            db.execute("INSERT INTO extension_runs VALUES ('run-ok','idem-2','ext-1','succeeded',?,2)",
                       (json.dumps({'id': 'run-ok', 'status': 'succeeded'}),))
            db.execute("UPDATE extension_schedules SET enabled=1,document=? WHERE id='sched-1'",
                       (json.dumps({'id': 'sched-1', 'revision': 2, 'enabled': True, 'last_run_id': 'run-ok', 'error': None}),))
        self.assertEqual(self.check('background')['status'], 'ok')

    def test_registration_marks_only_the_read_as_read_only(self):
        import mcp_server, operating_health, service
        names = {n for n, _, _ in service.TOOLS}
        self.assertTrue({'commerce_operating_health_get', 'commerce_operating_health_configure'} <= names)
        self.assertIn('commerce_operating_health_get', mcp_server.CONTROL_READ_ONLY)
        self.assertNotIn('commerce_operating_health_configure', mcp_server.CONTROL_READ_ONLY)
        self.assertEqual(self.app.invoke('commerce_operating_health_get', {}, 'test')['schema'], 'commerce-operating-health-v1')


if __name__ == '__main__':
    unittest.main()
