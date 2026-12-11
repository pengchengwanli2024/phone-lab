import { useEffect, useRef, useState } from 'react';
import { api, errorText } from './api';
import { Badge, Button, Empty, ErrorNotice, Panel } from './ui';
import { requestKey } from './adoption-types';
import './adoption.css';

interface BackupEntry {
  file: string;
  bytes: number;
  modified_at: number;
  verified_name: boolean;
  kind: 'manual' | 'automatic';
}

interface BackupCommand {
  key: string;
  kind: string;
  status: string;
  result: Record<string, unknown> | null;
  created_at: number;
  updated_at: number;
}

interface BackupStatus {
  backups: BackupEntry[];
  last_restore_drill: {
    status?: string;
    code?: string;
    backup?: string;
    recorded_at?: number;
    scope?: string;
  } | null;
  commands: BackupCommand[];
  scope: string;
  database_only: boolean;
  credentials_knowledge_media_included: boolean;
  full_private_asset_migration: {
    available: boolean;
    command: string;
    ui_execution: boolean;
    requires_private_target_and_manual_scope: boolean;
  };
  external_execution_allowed: false;
}

interface CommandResult {
  status: string;
  command_status?: string;
  code?: string;
  file?: string;
  backup?: string;
  scope?: string;
  live_state_written?: boolean;
  network_used?: boolean;
  restore?: { status?: string; code?: string };
}

function message(error: unknown) {
  const code = error instanceof Error ? error.message : '';
  if (code === 'backup_explicit_confirmation_required') {
    return '请先核对本机私有作用域并明确确认。';
  }
  if (code === 'backup_file_invalid') {
    return '备份文件名不在允许范围内。';
  }
  if (code === 'backup_idempotency_conflict') {
    return '本次请求编号已用于不同操作，请刷新后重新发起。';
  }
  return errorText(error);
}

function bytes(value: number) {
  if (!Number.isFinite(value)) return '—';
  if (value < 1024) return value + ' B';
  if (value < 1024 ** 2) return (value / 1024).toFixed(1) + ' KB';
  if (value < 1024 ** 3) return (value / 1024 ** 2).toFixed(1) + ' MB';
  return (value / 1024 ** 3).toFixed(1) + ' GB';
}

function time(value?: number) {
  return value ? new Date(value * 1000).toLocaleString('zh-CN') : '未记录';
}

export function BackupPage() {
  const [data, setData] = useState<BackupStatus | null>(null);
  const [selected, setSelected] = useState('');
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState<'status' | 'create' | 'drill' | ''>('status');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [result, setResult] = useState<CommandResult | null>(null);
  const generation = useRef(0);
  const keys = useRef(new Map<string, string>());

  async function load() {
    const request = ++generation.current;
    setBusy('status');
    setError('');
    try {
      const value = await api<BackupStatus>('commerce_backup_status');
      if (request !== generation.current) return;
      setData(value);
      setSelected((current) =>
        value.backups.some((backup) => backup.file === current)
          ? current
          : value.backups[0]?.file || '',
      );
    } catch (failure) {
      if (request === generation.current) setError(message(failure));
    } finally {
      if (request === generation.current) setBusy('');
    }
  }

  useEffect(() => {
    void load();
    return () => {
      generation.current++;
    };
  }, []);

  async function createBackup() {
    if (!confirmed || busy) return;
    const body = {confirmed: true};
    const request = ++generation.current;
    setBusy('create');
    setError('');
    setNotice('');
    setResult(null);
    try {
      const value = await api<CommandResult>('commerce_backup_create', {
        ...body,
        idempotency_key: requestKey(keys.current, 'create', body),
      });
      if (request !== generation.current) return;
      setResult(value);
      setNotice(
        value.status === 'backed_up'
          ? '数据库备份已创建并通过完整性检查。'
          : '备份结果需要核对。',
      );
      setConfirmed(false);
      await load();
    } catch (failure) {
      if (request === generation.current) setError(message(failure));
    } finally {
      if (request === generation.current) setBusy('');
    }
  }

  async function restoreDrill() {
    if (!confirmed || !selected || busy) return;
    const body = {backup_file: selected, confirmed: true};
    const request = ++generation.current;
    setBusy('drill');
    setError('');
    setNotice('');
    setResult(null);
    try {
      const value = await api<CommandResult>(
        'commerce_backup_restore_drill',
        {
          ...body,
          idempotency_key: requestKey(keys.current, 'drill', body),
        },
      );
      if (request !== generation.current) return;
      setResult(value);
      setNotice(
        value.status === 'passed'
          ? '隔离恢复已通过，临时副本能够打开服务并读回记录。'
          : '恢复演练未通过或仍缺少备份，请核对回执。',
      );
      setConfirmed(false);
      await load();
    } catch (failure) {
      if (request === generation.current) setError(message(failure));
    } finally {
      if (request === generation.current) setBusy('');
    }
  }

  const drill = data?.last_restore_drill;
  return (
    <div
      className="r-page r-backup"
      data-ai-page="backup"
      data-ai-context={JSON.stringify({
        source: 'local',
        scope: 'database_only',
        external_execution_allowed: false,
      })}
    >
      <div className="r-page-heading">
        <div>
          <h1>备份与恢复</h1>
          <p>在私有状态目录创建数据库备份，并在临时副本中实际读回服务记录。</p>
        </div>
        <Button disabled={!!busy} onClick={() => void load()}>
          {busy === 'status' ? '正在读取…' : '刷新状态'}
        </Button>
      </div>
      <p className="adoption-notice">
        数据库备份不包含凭据、连接配置、知识库或媒体。完整私有资产迁移继续使用独立命令，
        需要明确源目录、目标目录和附件范围。
      </p>
      <ErrorNotice>{error}</ErrorNotice>
      {notice && (
        <p className="adoption-notice" role="status">
          {notice}
        </p>
      )}
      {data ? (
        <>
          <Panel title="恢复状态">
            <dl className="r-release-facts">
              <div>
                <dt>备份范围</dt>
                <dd>仅数据库</dd>
              </div>
              <div>
                <dt>可用备份</dt>
                <dd>{data.backups.length}</dd>
              </div>
              <div>
                <dt>最近演练</dt>
                <dd>
                  <Badge
                    tone={
                      drill?.status === 'passed'
                        ? 'success'
                        : drill
                          ? 'warning'
                          : 'gray'
                    }
                  >
                    {drill?.status || '尚无记录'}
                  </Badge>
                </dd>
              </div>
              <div>
                <dt>演练时间</dt>
                <dd>{time(drill?.recorded_at)}</dd>
              </div>
              <div className="r-release-fact-wide">
                <dt>演练备份</dt>
                <dd><code>{drill?.backup || '未记录'}</code></dd>
              </div>
            </dl>
          </Panel>
          <Panel title="数据库备份">
            {data.backups.length ? (
              <>
                <label className="ui-field">
                  选择恢复演练所用备份
                  <select
                    value={selected}
                    disabled={!!busy}
                    onChange={(event) => {
                      setSelected(event.target.value);
                      setResult(null);
                    }}
                  >
                    {data.backups.map((backup) => (
                      <option value={backup.file} key={backup.file}>
                        {backup.file} · {backup.kind === 'manual' ? '手动' : '自动'} ·{' '}
                        {bytes(backup.bytes)} · {time(backup.modified_at)}
                      </option>
                    ))}
                  </select>
                </label>
                <p className="r-footnote">
                  仅允许选择已验证命名的备份文件。演练不会覆盖日常状态，也不会访问网络。
                </p>
              </>
            ) : (
              <Empty>当前还没有数据库备份。先创建一份再执行恢复演练。</Empty>
            )}
            <label className="adoption-check">
              <input
                type="checkbox"
                checked={confirmed}
                disabled={!!busy}
                onChange={(event) => setConfirmed(event.target.checked)}
              />
              我确认本次操作只作用于本机私有状态目录，理解数据库备份不包含媒体、知识库和凭据。
            </label>
            <div className="adoption-actions">
              <Button
                primary
                disabled={!!busy || !confirmed}
                onClick={() => void createBackup()}
              >
                {busy === 'create' ? '正在备份…' : '创建数据库备份'}
              </Button>
              <Button
                disabled={!!busy || !confirmed || !selected}
                onClick={() => void restoreDrill()}
              >
                {busy === 'drill' ? '正在恢复并读回…' : '运行隔离恢复演练'}
              </Button>
            </div>
          </Panel>
          {result && (
            <Panel title="本次操作回执">
              <pre className="r-readable">
                {JSON.stringify(result, null, 2)}
              </pre>
            </Panel>
          )}
          <Panel title="完整私有资产迁移">
            <p>
              数据库恢复通过不代表整套部署可恢复。知识目录、媒体、附件和配置需通过
              独立迁移包纳入清单与哈希校验。
            </p>
            <details>
              <summary>命令行模板</summary>
              <pre className="r-readable">
                {data.full_private_asset_migration.command}
              </pre>
            </details>
            <p className="r-footnote">
              本页不执行该命令，避免把任意目录读取或覆盖日常状态。
            </p>
          </Panel>
          <Panel title="操作历史">
            {data.commands.length ? (
              <div
                className="r-table-wrap"
                role="region"
                aria-label="备份操作历史"
                tabIndex={0}
              >
                <table className="data-table">
                  <caption className="sr-only">备份操作历史</caption>
                  <thead>
                    <tr>
                      <th scope="col">操作</th>
                      <th scope="col">状态</th>
                      <th scope="col">更新时间</th>
                      <th scope="col">结果标识</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.commands.map((command) => (
                      <tr key={command.key}>
                        <th scope="row">
                          {command.kind === 'database_backup'
                            ? '数据库备份'
                            : '恢复演练'}
                        </th>
                        <td>{command.status}</td>
                        <td>{time(command.updated_at)}</td>
                        <td>
                          {String(
                            command.result?.file ||
                              command.result?.backup ||
                              command.result?.code ||
                              '—',
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <Empty>尚无本页操作记录。</Empty>
            )}
          </Panel>
        </>
      ) : (
        <Empty>{busy === 'status' ? '正在读取备份状态。' : '备份状态暂不可用。'}</Empty>
      )}
    </div>
  );
}
