import { useEffect, useRef, useState } from 'react';
import { api, errorText } from './api';
import { Badge, Button, Empty, ErrorNotice, Panel } from './ui';

const hostNames: Record<string, string> = {
  dsh: 'Harness',
  hermes: 'Hermes',
  codex: 'Codex',
};

interface Host {
  id: string;
  name: string;
  eligible: boolean;
  available: boolean;
  provider: string | null;
  model: string | null;
  route_sha256: string | null;
}

interface Routing {
  enabled: boolean;
  priority: string[];
  revision: string;
  hosts: Host[];
}

function message(error: unknown) {
  const code =
    error instanceof Error
      ? error.message
      : typeof (error as {message?: unknown})?.message === 'string'
        ? (error as {message: string}).message
        : '';
  if (code === 'host_routing_revision_conflict') {
    return '智能选端配置已被其它窗口更新。请刷新后重新核对顺序。';
  }
  if (code === 'host_routing_idempotency_conflict') {
    return '本次保存请求已用于不同配置，请刷新后重新保存。';
  }
  if (code === 'host_routing_invalid_priority') {
    return 'Harness、Hermes、Codex 必须各出现一次。';
  }
  if (code === 'host_routing_explicit_confirmation_required') {
    return '请核对启停、顺序和可用状态后明确确认。';
  }
  return errorText(error);
}

export function RoutingPage() {
  const [data, setData] = useState<Routing | null>(null);
  const [enabled, setEnabled] = useState(false);
  const [priority, setPriority] = useState(['dsh', 'hermes', 'codex']);
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const generation = useRef(0);
  const intent = useRef<{fingerprint: string; key: string} | null>(null);

  async function load() {
    const request = ++generation.current;
    setBusy(true);
    setError('');
    try {
      const value = await api<Routing>('commerce_execution_routing_get');
      if (request !== generation.current) return;
      setData(value);
      setEnabled(value.enabled);
      setPriority(value.priority);
      setConfirmed(false);
      setNotice('');
      intent.current = null;
    } catch (failure) {
      if (request === generation.current) setError(message(failure));
    } finally {
      if (request === generation.current) setBusy(false);
    }
  }

  useEffect(() => {
    void load();
    return () => {
      generation.current++;
    };
  }, []);

  function move(index: number, direction: -1 | 1) {
    const target = index + direction;
    if (target < 0 || target >= priority.length) return;
    const next = [...priority];
    [next[index], next[target]] = [next[target], next[index]];
    setPriority(next);
    setNotice('');
  }

  async function save() {
    if (!data || !confirmed || busy) return;
    const body = {
      enabled,
      priority,
      expected_revision: data.revision,
      confirmed: true,
    };
    const fingerprint = JSON.stringify(body);
    const key =
      intent.current?.fingerprint === fingerprint
        ? intent.current.key
        : crypto.randomUUID();
    intent.current = {fingerprint, key};
    const request = ++generation.current;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const value = await api<Routing>('commerce_execution_routing_configure', {
        ...body,
        idempotency_key: key,
      });
      if (request !== generation.current) return;
      setData(value);
      setEnabled(value.enabled);
      setPriority(value.priority);
      setConfirmed(false);
      intent.current = null;
      setNotice(
        value.enabled
          ? '智能选端已保存。新请求会按提交时的在线顺序选择第一个合格执行端。'
          : '智能选端已停用。新请求继续使用明确选择的模型或共享工作台。',
      );
    } catch (failure) {
      if (request === generation.current) setError(message(failure));
    } finally {
      if (request === generation.current) setBusy(false);
    }
  }

  const byId = Object.fromEntries((data?.hosts || []).map((host) => [host.id, host]));
  const changed =
    !!data &&
    (enabled !== data.enabled ||
      priority.join(',') !== data.priority.join(','));

  return (
    <div
      className="r-page r-routing"
      data-ai-page="routing"
      data-ai-context={JSON.stringify({
        source: 'local',
        enabled,
        priority,
        external_execution_allowed: false,
      })}
    >
      <div className="r-page-heading">
        <div>
          <h1>智能选端</h1>
          <p>一次任务只交付一个主执行端。按保存的优先顺序选择提交时在线的第一个合格端。</p>
        </div>
        <Button disabled={busy} onClick={() => void load()}>
          刷新状态
        </Button>
      </div>
      <p className="adoption-notice">
        这里保存的是未来新请求的选端策略。已有运行、结果未知或已接收的平台动作不会被接管、换端或重发。
      </p>
      <ErrorNotice>{error}</ErrorNotice>
      {notice && <p className="adoption-notice" role="status">{notice}</p>}
      {busy && !data ? (
        <Empty>正在读取执行端与配置。</Empty>
      ) : data ? (
        <>
          <Panel title="启停与优先顺序">
            <label className="adoption-check">
              <input
                type="checkbox"
                checked={enabled}
                disabled={busy}
                onChange={(event) => {
                  setEnabled(event.target.checked);
                  setNotice('');
                }}
              />
              启用智能选端
            </label>
            <ol className="adoption-list r-routing-list">
              {priority.map((id, index) => {
                const host = byId[id];
                return (
                  <li key={id}>
                    <div>
                      <strong>
                        {index + 1}. {hostNames[id]}
                      </strong>
                      <div>
                        {host?.eligible ? (
                          <Badge tone={host.available ? 'success' : 'warning'}>
                            {host.available ? '当前可用' : '当前不可用'}
                          </Badge>
                        ) : (
                          <Badge tone="gray">未登记合格路线</Badge>
                        )}
                        {host?.provider && host.model && (
                          <small>
                            {' '}
                            {host.provider} / {host.model}
                          </small>
                        )}
                      </div>
                    </div>
                    <div className="r-actions">
                      <Button
                        type="button"
                        aria-label={`上调${hostNames[id]}`}
                        disabled={busy || index === 0}
                        onClick={() => move(index, -1)}
                      >
                        上移
                      </Button>
                      <Button
                        type="button"
                        aria-label={`下调${hostNames[id]}`}
                        disabled={busy || index === priority.length - 1}
                        onClick={() => move(index, 1)}
                      >
                        下移
                      </Button>
                    </div>
                  </li>
                );
              })}
            </ol>
            <p className="r-footnote">
              当前配置版本：<code>{data.revision}</code>
              {!enabled && ' · 停用'}
            </p>
            <label className="adoption-check">
              <input
                type="checkbox"
                checked={confirmed}
                disabled={busy || !changed}
                onChange={(event) => setConfirmed(event.target.checked)}
              />
              我已核对三个执行端各只出现一次、当前可用状态和未来新请求的适用范围。
            </label>
            <div className="adoption-actions">
              <Button
                primary
                disabled={busy || !changed || !confirmed}
                onClick={() => void save()}
              >
                {busy ? '正在保存…' : '保存智能选端策略'}
              </Button>
            </div>
          </Panel>
          <Panel title="执行端状态">
            <div
              className="r-table-wrap"
              role="region"
              aria-label="执行端状态"
              tabIndex={0}
            >
              <table className="data-table">
                <caption className="sr-only">执行端状态</caption>
                <thead>
                  <tr>
                    <th scope="col">执行端</th>
                    <th scope="col">合格路线</th>
                    <th scope="col">当前可用</th>
                    <th scope="col">提供方 / 模型</th>
                    <th scope="col">路线摘要</th>
                  </tr>
                </thead>
                <tbody>
                  {data.hosts.map((host) => (
                    <tr key={host.id}>
                      <th scope="row">{host.name}</th>
                      <td>{host.eligible ? '是' : '否'}</td>
                      <td>{host.available ? '是' : '否'}</td>
                      <td>
                        {host.provider && host.model
                          ? `${host.provider} / ${host.model}`
                          : '未读取'}
                      </td>
                      <td>
                        <code>{host.route_sha256 || '—'}</code>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="r-footnote">
              程序存在只说明候选路线已登记。实际适配、登录和推理质量仍需按宿主版本单独验收。
            </p>
          </Panel>
        </>
      ) : (
        <Empty>当前无法读取智能选端配置。</Empty>
      )}
    </div>
  );
}
