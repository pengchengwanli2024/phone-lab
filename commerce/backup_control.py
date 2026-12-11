"""Explicit private database backup and restore drill controls.

This is not an automatic backup scheduler and it does not create a full asset
migration. Those remain separate, explicit operations.
"""
import json
import time

import backup_restore
from business_workflows.store import digest, encoded, text
from manage import backup as database_backup

READ_ONLY = {'commerce_backup_status'}


def definitions(schema, string):
    return [
        (
            'commerce_backup_status',
            '读取本机数据库备份、最近恢复演练和全量私有迁移边界；不创建或恢复文件',
            schema(),
        ),
        (
            'commerce_backup_create',
            '明确创建一份私有数据库在线备份；不包含凭据、知识库或媒体，不自动重试未知结果',
            schema(
                {
                    'confirmed': {'type': 'boolean'},
                    'idempotency_key': string,
                },
                ['confirmed', 'idempotency_key'],
            ),
        ),
        (
            'commerce_backup_restore_drill',
            '在临时目录恢复指定数据库备份并读取服务；不覆盖日常状态或访问网络',
            schema(
                {
                    'backup_file': {'type': 'string', 'maxLength': 80},
                    'confirmed': {'type': 'boolean'},
                    'idempotency_key': string,
                },
                ['confirmed', 'idempotency_key'],
            ),
        ),
    ]


class BackupControl:
    def __init__(self, service):
        self.service, self.core = service, service.core
        with self.core.db() as db:
            db.execute(
                'CREATE TABLE IF NOT EXISTS backup_commands('
                'key TEXT PRIMARY KEY,sha256 TEXT NOT NULL,kind TEXT NOT NULL,'
                'status TEXT NOT NULL,result TEXT,created REAL NOT NULL,updated REAL NOT NULL)'
            )

    def status(self):
        with self.core.db() as db:
            rows = db.execute(
                'SELECT key,kind,status,result,created,updated '
                'FROM backup_commands ORDER BY rowid DESC LIMIT 20'
            ).fetchall()
        backups = []
        candidates = backup_restore.backups(
            self.service.state,
            backup_restore.MANUAL,
        ) + backup_restore.backups(self.service.state)
        for path in sorted(
            candidates,
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        ):
            if path.exists():
                stat = path.stat()
                backups.append(
                    {
                        'file': path.name,
                        'bytes': stat.st_size,
                        'modified_at': stat.st_mtime,
                        'verified_name': True,
                        'kind': 'manual'
                        if backup_restore.MANUAL.fullmatch(path.name)
                        else 'automatic',
                    }
                )
            if len(backups) >= 20:
                break
        commands = []
        for key, kind, state, raw, created, updated in rows:
            commands.append(
                {
                    'key': key,
                    'kind': kind,
                    'status': state,
                    'result': json.loads(raw) if raw else None,
                    'created_at': created,
                    'updated_at': updated,
                }
            )
        return {
            'schema': 'commerce-backup-status-v1',
            'scope': 'database_only',
            'backups': backups,
            'last_restore_drill': backup_restore.last_record(
                self.service.state
            ),
            'commands': commands,
            'database_only': True,
            'credentials_knowledge_media_included': False,
            'full_private_asset_migration': {
                'available': True,
                'command': 'python3 commerce/state_migration.py pack SOURCE DESTINATION --assets LABEL DIRECTORY',
                'ui_execution': False,
                'requires_private_target_and_manual_scope': True,
            },
            'external_execution_allowed': False,
        }

    def _start(self, key, kind, body):
        text(key)
        fingerprint = digest(body)
        now = time.time()
        with self.core.db() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute(
                'SELECT sha256,kind,status,result FROM backup_commands WHERE key=?',
                (key,),
            ).fetchone()
            if old:
                if old[0] != fingerprint or old[1] != kind:
                    raise ValueError('backup_idempotency_conflict')
                return False, old
            db.execute(
                'INSERT INTO backup_commands VALUES (?,?,?,?,NULL,?,?)',
                (key, fingerprint, kind, 'running', now, now),
            )
        return True, None

    def _finish(self, key, status, result):
        with self.core.db() as db:
            db.execute(
                'UPDATE backup_commands SET status=?,result=?,updated=? WHERE key=?',
                (status, encoded(result), time.time(), key),
            )
        return {**result, 'command_status': status, 'command_key': key}

    def create(self, confirmed, idempotency_key):
        if confirmed is not True:
            raise ValueError('backup_explicit_confirmation_required')
        fresh, old = self._start(
            idempotency_key,
            'database_backup',
            {'confirmed': True},
        )
        if not fresh:
            if old[2] == 'running':
                return {
                    'status': 'unknown',
                    'code': 'backup_request_outcome_unknown',
                    'command_key': idempotency_key,
                }
            return {'status': old[2], **(json.loads(old[3]) if old[3] else {}),
                    'command_key': idempotency_key}
        try:
            result = database_backup(self.service.state)
            return self._finish(idempotency_key, 'completed', result)
        except Exception:
            return self._finish(
                idempotency_key,
                'failed',
                {
                    'code': 'backup_failed',
                    'scope': 'database_only',
                    'live_state_written': False,
                },
            )

    def restore_drill(self, confirmed, idempotency_key, backup_file=''):
        if confirmed is not True:
            raise ValueError('backup_explicit_confirmation_required')
        if backup_file and not (
            backup_restore.MANUAL.fullmatch(backup_file)
            or backup_restore.AUTO.fullmatch(backup_file)
        ):
            raise ValueError('backup_file_invalid')
        fresh, old = self._start(
            idempotency_key,
            'restore_drill',
            {'backup_file': backup_file, 'confirmed': True},
        )
        if not fresh:
            if old[2] == 'running':
                return {
                    'status': 'unknown',
                    'code': 'backup_request_outcome_unknown',
                    'command_key': idempotency_key,
                }
            return {'status': old[2], **(json.loads(old[3]) if old[3] else {}),
                    'command_key': idempotency_key}
        source = (
            self.service.state / 'backups' / backup_file
            if backup_file
            else None
        )
        result = backup_restore.drill(self.service.state, backup=source)
        backup_restore.record(self.service.state, result)
        return self._finish(
            idempotency_key,
            result['status'],
            result,
        )

    def invoke(self, name, args):
        action = name.removeprefix('commerce_backup_')
        return {
            'status': self.status,
            'create': self.create,
            'restore_drill': self.restore_drill,
        }[action](**args)
