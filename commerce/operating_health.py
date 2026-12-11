"""One read-only answer to "is the platform able to keep running unattended?".

Checks are local facts only: worker heartbeat, background faults, work nobody
will pick up, unconfirmed results, snapshot freshness, backup age and disk
space. A green result is not business acceptance. The optional daily database
backup is off until explicitly enabled and only ever deletes backups it made.
"""
from contextlib import closing
import json
import os
import re
import shutil
import sqlite3
import threading
import time

READ_ONLY = {'commerce_operating_health_get'}
ORDER = {'ok': 0, 'unknown': 1, 'warning': 2, 'critical': 3}
AUTO = re.compile(r'auto-commerce-\d{10,20}\.sqlite')
ANY = re.compile(r'(auto-)?commerce-\d{10,20}\.sqlite')
KEEP, DAY, RETRY_GAP = 7, 86400, 3600
FAULTS = {'media_error': '媒体制作', 'extension_error': '扩展与定时计划', 'team_error': '团队触发器',
          'engineering_error': '工程任务调度', 'operating_loop_error': '经营回路检查'}
SOURCE_NAMES = {'federal-reserve-press': '美联储', 'ecb-press': '欧洲央行', 'eia-energy': 'EIA',
                'wto-trade': 'WTO', 'hmrc-news': 'HMRC', 'uk-transport-news': '英国交通部',
                'usgs': 'USGS', 'gdacs': 'GDACS'}
SOURCE_ERRORS = {'duplicate_conflict': '发布方同一 ID 下出现不同内容',
                 'insufficient_records': '记录数量不足', 'route_failed': '三条读取路径均未通过'}
AGENT_ERRORS = {'agent_provider_outcome_unknown': '宿主返回结果未知',
                'agent_interrupted_no_automatic_resubmit': '执行中断，禁止自动重发'}


def definitions(schema, string):
    return [
        ('commerce_operating_health_get', '读取无人值守运行的本机健康检查：心跳、后台故障、无主任务、未知结果、快照时效、备份与磁盘；不代表经营验收', schema()),
        ('commerce_operating_health_configure', '启停每日本机数据库自动备份；只保留并清理自己生成的最近7份，不含凭据、素材与知识',
         schema({'auto_backup': {'type': 'boolean'}}, ['auto_backup'])),
    ]


class OperatingHealth:
    def __init__(self, service):
        self.service, self.core, self.state = service, service.core, service.state
        self._lock = threading.Lock();self._thread = None
        with self.core.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS operating_health_settings (id INTEGER PRIMARY KEY, auto_backup INTEGER NOT NULL, '
                       'last_backup REAL, last_error TEXT, last_attempt REAL)')
            columns = {r[1] for r in db.execute('PRAGMA table_info(operating_health_settings)')}
            if 'last_attempt' not in columns:
                db.execute('ALTER TABLE operating_health_settings ADD COLUMN last_attempt REAL')
            db.execute('INSERT OR IGNORE INTO operating_health_settings (id,auto_backup,last_backup,last_error) VALUES (1,0,NULL,NULL)')

    def invoke(self, name, args):
        if name == 'commerce_operating_health_get': return self.get(**args)
        if name == 'commerce_operating_health_configure': return self.configure(**args)
        raise ValueError('unknown_tool')

    def _settings(self):
        with self.core.db() as db:
            row = db.execute('SELECT auto_backup,last_backup,last_error,last_attempt FROM operating_health_settings WHERE id=1').fetchone()
        return {'auto_backup': bool(row[0]), 'last_backup': row[1], 'last_error': row[2], 'last_attempt': row[3]}

    def configure(self, auto_backup):
        if type(auto_backup) is not bool: raise ValueError('operating_health_invalid_setting')
        with self.core.db() as db:
            db.execute('UPDATE operating_health_settings SET auto_backup=? WHERE id=1', (int(auto_backup),))
        return self.get()

    # ---- backup -------------------------------------------------------
    def _folder(self):
        return self.state / 'backups'

    def _backups(self, pattern=ANY):
        folder = self._folder()
        if not folder.is_dir() or folder.is_symlink(): return []
        rows = [p for p in folder.iterdir() if pattern.fullmatch(p.name) and p.is_file() and not p.is_symlink()]
        return sorted(rows, key=lambda p: p.stat().st_mtime, reverse=True)

    def backup_now(self, at=None):
        """Online copy with integrity check. Database only."""
        at = time.time() if at is None else at
        folder = self._folder()
        path = folder / ('auto-commerce-' + str(time.time_ns()) + '.sqlite')
        error = None
        partial_copy = False
        try:
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            if folder.is_symlink(): raise ValueError('operating_health_backup_folder_invalid')
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            partial_copy = True
            os.close(fd)
            with closing(sqlite3.connect((self.state / 'commerce.sqlite').as_uri() + '?mode=ro', uri=True)) as current, closing(sqlite3.connect(path)) as copy:
                current.backup(copy)
                if copy.execute('PRAGMA integrity_check').fetchone()[0] != 'ok': raise ValueError('integrity')
            partial_copy = False
            # Retention touches only files this method created.
            for old in self._backups(AUTO)[KEEP:]:
                old.unlink()
        except (OSError, sqlite3.Error, ValueError):
            error = 'operating_health_backup_failed'
            if partial_copy:
                try: path.unlink()
                except OSError: pass
        with self.core.db() as db:
            if error: db.execute('UPDATE operating_health_settings SET last_error=? WHERE id=1', (error,))
            else: db.execute('UPDATE operating_health_settings SET last_backup=?,last_error=NULL WHERE id=1', (at,))
        return {'status': 'failed' if error else 'backed_up', 'error': error, 'scope': 'database_only'}

    def tick(self, at=None):
        at = time.time() if at is None else at
        settings = self._settings()
        if not settings['auto_backup'] or (settings['last_backup'] or 0) + DAY > at: return
        # A failed attempt must not repeat on every tick (the worker ticks every 2s).
        # The attempt is stamped before the copy starts, so a crash cannot cause a
        # retry storm either.
        if (settings['last_attempt'] or 0) + RETRY_GAP > at: return
        with self._lock:
            if self._thread and self._thread.is_alive(): return
            with self.core.db() as db:
                db.execute('UPDATE operating_health_settings SET last_attempt=? WHERE id=1', (at,))
            self._thread = threading.Thread(target=self.backup_now, name='commerce-auto-backup', daemon=True)
            self._thread.start()

    # ---- checks -------------------------------------------------------
    def _failed_schedules(self):
        with self.core.db() as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {'extension_schedules', 'extension_runs'} <= tables: return 0
            count = 0
            for raw, in db.execute('SELECT document FROM extension_schedules WHERE enabled=1 LIMIT 100'):
                doc = json.loads(raw)
                if doc.get('error'): count += 1; continue
                run_id = doc.get('last_run_id')
                if not run_id: continue
                row = db.execute('SELECT status FROM extension_runs WHERE id=?', (run_id,)).fetchone()
                if row and row[0] in ('failed', 'interrupted', 'unknown'): count += 1
            return count

    def get(self, at=None):
        at = time.time() if at is None else at
        checks = []
        def add(ident, status, label, detail, target='connections'):
            checks.append({'id': ident, 'status': status, 'label': label, 'detail': detail, 'target': target})
        with self.core.db() as db:
            clock = db.execute("SELECT expires FROM runtime_leases WHERE id='clock'").fetchone()
        # Count through the attention projection so a checked-and-closed outcome is settled,
        # while the same request ending differently counts again. An unreadable source is unknown.
        try:
            rows, errors = self.service.attention._collect(include_followups=False)
            unknown_rows = [row for row in rows if row['source'] == 'agent' and row.get('status') in ('unknown', 'interrupted')]
            unconfirmed = None if errors else len({row['source_id'] for row in unknown_rows})
            unknown_detail = None
            if unconfirmed:
                reasons = set()
                ages = []
                run_ids = sorted({row['source_id'] for row in unknown_rows[:8]})
                run_meta = {}
                if run_ids:
                    placeholders = ','.join('?' for _ in run_ids)
                    with self.core.db() as db:
                        for ident, raw, created in db.execute(
                                f'SELECT id,result,created FROM agent_runs WHERE id IN ({placeholders})', tuple(run_ids)):
                            try: result = json.loads(raw) if raw else None
                            except (TypeError, ValueError): result = None
                            run_meta[ident] = (result, created)
                for run_id in run_ids:
                    result, created = run_meta.get(run_id, (None, None))
                    error = (result or {}).get('error') if isinstance(result, dict) else None
                    if isinstance(error, str):
                        reasons.add(AGENT_ERRORS.get(error, error))
                    if isinstance(created, (int, float)) and created > 0:
                        ages.append(max(0, at - created))
                unknown_detail = f'{unconfirmed} 条结果未知或已中断，需要核对原请求'
                if reasons:
                    unknown_detail += '；原因：' + '、'.join(sorted(reasons)[:3])
                if ages:
                    oldest = max(ages)
                    span = (f'{int(oldest // 86400)} 天' if oldest >= 86400 else
                            f'{int(oldest // 3600)} 小时' if oldest >= 3600 else
                            f'{int(oldest // 60)} 分钟')
                    unknown_detail += f'；最早约 {span}'
                unknown_detail += '；不会自动重发'
        except (ValueError, KeyError, TypeError, sqlite3.Error):
            unconfirmed = None
            unknown_detail = None
        try:
            failed_schedules = self._failed_schedules()
        except (ValueError, KeyError, TypeError, sqlite3.Error):
            failed_schedules = None
        alive = bool(clock and clock[0] > at)
        add('worker', 'ok' if alive else 'critical', '后台工作器', '正在运行' if alive else '没有在运行，排队任务和定时计划不会被处理')
        lifecycle = self.service.capability_lifecycle.status()
        faults = [label for key, label in FAULTS.items() if lifecycle.get(key)]
        if faults:
            add('background', 'critical', '后台周期任务', '正在失败：' + '、'.join(faults))
        elif failed_schedules is None:
            add('background', 'unknown', '后台周期任务', '未读到定时计划运行状态', 'tasks')
        elif failed_schedules:
            add('background', 'warning', '后台周期任务', f'{failed_schedules} 项已启用定时计划最近一次运行未完成，需要核对', 'tasks')
        else:
            add('background', 'ok', '后台周期任务', '没有报错')
        parked = self.service.task_dispatch.get()['unassigned']
        add('unassigned', 'warning' if parked else 'ok', '排队任务', f'{parked} 条已登记但没有执行者，需要明确执行或取消' if parked else '没有无主任务', 'tasks')
        if unconfirmed is None: add('unconfirmed', 'unknown', '模型请求', '未读全待核对事项', 'tasks')
        else: add('unconfirmed', 'warning' if unconfirmed else 'ok', '模型请求',
                  unknown_detail if unconfirmed else '没有未确认的结果', 'tasks')
        try:
            live = self.service.live.status()
            if not live['configured']:
                add('snapshots', 'unknown', '店铺快照', '尚未接入店铺', 'platforms')
            else:
                stale = [name for key, name in (('orders', '订单'), ('stock', '库存'), ('sales', '销量')) if not live[key]['fresh']]
                detail = ('已过期或缺失：' + '、'.join(stale)) if stale else '订单、库存、销量均在有效期内'
                if '销量' in stale:
                    wait = self.service.live.sales_backoff()
                    if wait:
                        minutes = (wait + 59) // 60
                        detail += f'；销量接口被平台限流，约 {minutes} 分钟后解除本地退避'
                        if live.get('sync_enabled') and live.get('timer_running'):
                            detail += '，随后按同步计划再读'
                        else:
                            detail += '，当前没有运行中的自动同步计划'
                add('snapshots', 'warning' if stale else 'ok', '店铺快照', detail, 'platforms')
        except (ValueError, KeyError, OSError):
            add('snapshots', 'unknown', '店铺快照', '未读到连接状态', 'platforms')
        try:
            endurance = self.service.collections.endurance_status()
            state = endurance.get('status')
            samples = endurance.get('samples', 0)
            elapsed = float(endurance.get('elapsed_seconds') or 0)
            gap = endurance.get('max_gap_seconds')
            errors = endurance.get('observation_errors', 0)
            if state == 'passed' and endurance.get('formal_acceptance') is True:
                hours = elapsed / 3600
                add('stability', 'ok', '采集稳定性',
                    f'完整窗口已通过：{hours:.1f} 小时、{samples} 个样本、最大间隔 {gap} 秒、观察错误 {errors} 次',
                    'intelligence')
            elif state == 'in_progress':
                add('stability', 'warning', '采集稳定性',
                    f'观察窗口进行中：{elapsed / 3600:.1f} 小时、{samples} 个样本；完整时长前不判通过',
                    'intelligence')
            elif state in (None, 'not_started_or_unavailable'):
                add('stability', 'unknown', '采集稳定性', '尚未读到独立观察窗口', 'intelligence')
            elif state == 'stale_observer':
                add('stability', 'warning', '采集稳定性', '观察器已停止更新，当前窗口不能通过', 'intelligence')
            else:
                add('stability', 'warning', '采集稳定性', f'独立观察窗口未通过：{state}', 'intelligence')
        except (ValueError, KeyError, TypeError, OSError):
            add('stability', 'unknown', '采集稳定性', '未读到独立观察窗口', 'intelligence')
        try:
            public = self.service.autonomy.status()['public_collection']
            if not public.get('enabled'):
                add('public_sources', 'ok', '公开情报源', '采集计划已暂停；店铺数据不受影响', 'intelligence')
            else:
                failed = []
                for ident, item in public.get('result', {}).items():
                    status = item.get('status')
                    if status in ('failed', 'conflict', 'unverified', 'interrupted', 'not_collected'):
                        reason = SOURCE_ERRORS.get(item.get('error'), item.get('error') or '尚无完成回执')
                        failed.append(f"{SOURCE_NAMES.get(ident, ident)}（{reason}）")
                if failed:
                    add('public_sources', 'warning', '公开情报源',
                        '最近一次未通过：' + '、'.join(failed) + '；旧快照保留', 'intelligence')
                else:
                    add('public_sources', 'ok', '公开情报源',
                        '最近一次采集没有失败来源；建议时间和快照分别查看', 'intelligence')
        except (ValueError, KeyError, TypeError, OSError):
            add('public_sources', 'unknown', '公开情报源', '未读到公开源采集状态', 'intelligence')
        settings = self._settings();backups = self._backups()
        age = at - backups[0].stat().st_mtime if backups else None
        if settings['last_error']: add('backup', 'warning', '数据库备份', '最近一次自动备份失败')
        elif age is None: add('backup', 'warning', '数据库备份', '还没有备份')
        elif age > 2 * DAY: add('backup', 'warning', '数据库备份', f'最近一份在 {int(age // DAY)} 天前；自动备份{"已开启" if settings["auto_backup"] else "未开启"}')
        else: add('backup', 'ok', '数据库备份', '最近一份在 2 天内；仅含数据库，不含凭据、素材与知识')
        try:
            import backup_restore
            last = backup_restore.last_record(self.state)
        except (ImportError, OSError):
            last = None
        if not backups:
            pass  # Nothing to restore yet; the backup check above already says so.
        elif last is None:
            add('restorable', 'warning', '备份可恢复性', '还没有做过恢复演练；演练可用 manage.py restore-drill 执行', 'connections')
        elif last.get('status') == 'passed' and at - (last.get('recorded_at') or 0) <= 7 * DAY:
            add('restorable', 'ok', '备份可恢复性', '最近 7 天内演练通过：备份可恢复并读出关键数据')
        elif last.get('status') == 'passed':
            add('restorable', 'warning', '备份可恢复性', f'最近一次演练在 {int((at - (last.get("recorded_at") or 0)) // DAY)} 天前，建议重跑', 'connections')
        else:
            add('restorable', 'warning', '备份可恢复性', '最近一次演练未通过：' + str(last.get('code') or last.get('status')), 'connections')
        try:
            free = shutil.disk_usage(self.state).free
            add('disk', 'critical' if free < 1024 ** 3 else 'warning' if free < 5 * 1024 ** 3 else 'ok', '磁盘空间',
                f'剩余约 {free // 1024 ** 3} GB')
        except OSError:
            add('disk', 'unknown', '磁盘空间', '未读到')
        worst = max((c['status'] for c in checks), key=ORDER.get)
        return {'schema': 'commerce-operating-health-v1', 'status': worst, 'checks': checks, 'checked_at': at,
                'auto_backup': settings['auto_backup'], 'auto_backup_count': len(self._backups(AUTO)),
                'availability': 'local_user_session_awake_only', 'business_acceptance': False}
